from ryu.base import app_manager
from ryu.controller import ofp_event
from ryu.controller.handler import (
    CONFIG_DISPATCHER,
    MAIN_DISPATCHER,
    DEAD_DISPATCHER,
    set_ev_cls,
)
from ryu.ofproto import ofproto_v1_3
from ryu.lib.packet import packet, ethernet, ether_types
from ryu.lib import hub
from collections import defaultdict
import time
import logging

LOG = logging.getLogger("BandwidthController")
LOG.setLevel(logging.INFO)

POLL_INTERVAL = 2


class BandwidthController(app_manager.RyuApp):

    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]

    def __init__(self, *args, **kwargs):
        super(BandwidthController, self).__init__(*args, **kwargs)
        self.mac_to_port = {}
        self.datapaths   = {}
        self.prev_bytes  = defaultdict(dict)
        self.prev_time   = {}
        self.bandwidth   = defaultdict(dict)
        self._monitor_thread = hub.spawn(self._monitor_loop)
        LOG.info("BandwidthController started (poll every %ds)", POLL_INTERVAL)

    # ── helpers ────────────────────────────────────────────────────────────

    def _install_flow(self, datapath, match, actions,
                      priority=1, idle_timeout=0, hard_timeout=0):
        ofp    = datapath.ofproto
        parser = datapath.ofproto_parser
        inst   = [parser.OFPInstructionActions(ofp.OFPIT_APPLY_ACTIONS, actions)]
        mod    = parser.OFPFlowMod(
            datapath=datapath,
            priority=priority,
            match=match,
            instructions=inst,
            idle_timeout=idle_timeout,
            hard_timeout=hard_timeout,
        )
        datapath.send_msg(mod)

    def _flood(self, datapath, in_port, msg):
        ofp    = datapath.ofproto
        parser = datapath.ofproto_parser
        out    = parser.OFPPacketOut(
            datapath=datapath,
            buffer_id=msg.buffer_id,
            in_port=in_port,
            actions=[parser.OFPActionOutput(ofp.OFPP_FLOOD)],
            data=msg.data if msg.buffer_id == ofp.OFP_NO_BUFFER else b"",
        )
        datapath.send_msg(out)

    # ── switch connect / disconnect ────────────────────────────────────────

    @set_ev_cls(ofp_event.EventOFPSwitchFeatures, CONFIG_DISPATCHER)
    def switch_features_handler(self, ev):
        dp     = ev.msg.datapath
        ofp    = dp.ofproto
        parser = dp.ofproto_parser
        match  = parser.OFPMatch()
        acts   = [parser.OFPActionOutput(ofp.OFPP_CONTROLLER, ofp.OFPCML_NO_BUFFER)]
        self._install_flow(dp, match, acts, priority=0)
        LOG.info("Switch %s connected; table-miss installed", str(dp.id))

    @set_ev_cls(ofp_event.EventOFPStateChange, [MAIN_DISPATCHER, DEAD_DISPATCHER])
    def state_change_handler(self, ev):
        dp = ev.datapath
        if dp is None:
            return
        dpid = dp.id
        if dpid is None:
            return
        if ev.state == MAIN_DISPATCHER:
            self.datapaths[dpid] = dp
            self.prev_time[dpid] = time.time()
            LOG.info("Datapath %s registered", str(dpid))
        elif ev.state == DEAD_DISPATCHER:
            self.datapaths.pop(dpid, None)
            LOG.info("Datapath %s removed", str(dpid))

    # ── packet in ─────────────────────────────────────────────────────────

    @set_ev_cls(ofp_event.EventOFPPacketIn, MAIN_DISPATCHER)
    def packet_in_handler(self, ev):
        msg     = ev.msg
        dp      = msg.datapath
        ofp     = dp.ofproto
        parser  = dp.ofproto_parser
        in_port = msg.match["in_port"]
        dpid    = dp.id

        pkt = packet.Packet(msg.data)
        eth = pkt.get_protocols(ethernet.ethernet)[0]

        if eth.ethertype == ether_types.ETH_TYPE_LLDP:
            return

        src = eth.src
        dst = eth.dst

        self.mac_to_port.setdefault(dpid, {})
        self.mac_to_port[dpid][src] = in_port

        if dst in self.mac_to_port[dpid]:
            out_port = self.mac_to_port[dpid][dst]
            match    = parser.OFPMatch(in_port=in_port, eth_dst=dst, eth_src=src)
            actions  = [parser.OFPActionOutput(out_port)]
            self._install_flow(dp, match, actions,
                               priority=10, idle_timeout=30, hard_timeout=60)
            LOG.info("INSTALL dpid=%s  %s -> %s  port %d -> %d",
                     str(dpid), src, dst, in_port, out_port)
            out = parser.OFPPacketOut(
                datapath=dp,
                buffer_id=msg.buffer_id,
                in_port=in_port,
                actions=actions,
                data=msg.data if msg.buffer_id == ofp.OFP_NO_BUFFER else b"",
            )
            dp.send_msg(out)
        else:
            self._flood(dp, in_port, msg)

    # ── stats polling ──────────────────────────────────────────────────────

    def _monitor_loop(self):
        while True:
            for dp in list(self.datapaths.values()):
                self._req_flow_stats(dp)
                self._req_port_stats(dp)
            hub.sleep(POLL_INTERVAL)

    def _req_flow_stats(self, datapath):
        parser = datapath.ofproto_parser
        req    = parser.OFPFlowStatsRequest(datapath)
        datapath.send_msg(req)

    def _req_port_stats(self, datapath):
        parser = datapath.ofproto_parser
        ofp    = datapath.ofproto
        req    = parser.OFPPortStatsRequest(datapath, 0, ofp.OFPP_ANY)
        datapath.send_msg(req)

    @set_ev_cls(ofp_event.EventOFPFlowStatsReply, MAIN_DISPATCHER)
    def flow_stats_reply_handler(self, ev):
        dpid = ev.msg.datapath.id
        now  = time.time()
        dt   = now - self.prev_time.get(dpid, now)
        if dt <= 0:
            return

        LOG.info("=== Flow stats  dpid=%s  dt=%.2fs ===", str(dpid), dt)

        for stat in ev.msg.body:
            m       = stat.match
            src     = m.get("eth_src", "*")
            dst     = m.get("eth_dst", "*")
            port    = m.get("in_port", "*")
            key     = "%s -> %s (in:%s)" % (src, dst, str(port))
            total   = stat.byte_count
            prev    = self.prev_bytes[dpid].get(key, total)
            delta   = total - prev
            mbps    = (delta * 8) / (dt * 1000000.0)

            self.bandwidth[dpid][key]   = round(mbps, 4)
            self.prev_bytes[dpid][key]  = total

            LOG.info("  %-50s  %8d bytes  %.4f Mbps", key, total, mbps)

        self.prev_time[dpid] = now

    @set_ev_cls(ofp_event.EventOFPPortStatsReply, MAIN_DISPATCHER)
    def port_stats_reply_handler(self, ev):
        dpid = ev.msg.datapath.id
        LOG.info("=== Port stats  dpid=%s ===", str(dpid))
        for stat in ev.msg.body:
            LOG.info("  port %s  tx=%d B  rx=%d B  tx_pkt=%d  rx_pkt=%d",
                     str(stat.port_no),
                     stat.tx_bytes, stat.rx_bytes,
                     stat.tx_packets, stat.rx_packets)
