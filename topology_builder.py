#!/usr/bin/env python3
"""
SDN Bandwidth Measurement – Mininet Topology Builder (Problem 10)
=================================================================
Builds one of three network topologies and connects them to the
remote Ryu controller, then runs automated bandwidth tests via iperf.

Topologies
----------
  linear  – h1 — s1 — s2 — s3 — h4   (single path, baseline)
  tree    – depth-2 binary tree       (shared uplinks, contention)
  star    – 1 core switch + 4 hosts   (all-to-one, max contention)

Usage
-----
  sudo python3 topology_builder.py --topo linear
  sudo python3 topology_builder.py --topo tree
  sudo python3 topology_builder.py --topo star
  sudo python3 topology_builder.py --topo all    # run all three sequentially
"""

import argparse
import time
import sys

from mininet.net import Mininet
from mininet.node import RemoteController, OVSKernelSwitch
from mininet.link import TCLink
from mininet.topo import Topo
from mininet.log import setLogLevel, info
from mininet.cli import CLI
from mininet.util import dumpNodeConnections


# ═══════════════════════════════════════════ topology definitions

class LinearTopo(Topo):
    """
    h1 ─ s1 ─ s2 ─ s3 ─ h4
              |
              h2
         s1 ─ h3  (connected to s2)

    Actual wiring: h1-s1, h2-s1, h3-s2, h4-s3, s1-s2, s2-s3
    Bandwidth caps: access links 100 Mbps, core 1 Gbps.
    """
    def build(self):
        s1 = self.addSwitch("s1")
        s2 = self.addSwitch("s2")
        s3 = self.addSwitch("s3")

        h1 = self.addHost("h1", ip="10.0.0.1/24")
        h2 = self.addHost("h2", ip="10.0.0.2/24")
        h3 = self.addHost("h3", ip="10.0.0.3/24")
        h4 = self.addHost("h4", ip="10.0.0.4/24")

        # Access links  – 100 Mbps, 1 ms RTT
        self.addLink(h1, s1, bw=100, delay="1ms")
        self.addLink(h2, s1, bw=100, delay="1ms")
        self.addLink(h3, s2, bw=100, delay="1ms")
        self.addLink(h4, s3, bw=100, delay="1ms")

        # Core links – 1 Gbps, 0.5 ms RTT
        self.addLink(s1, s2, bw=1000, delay="0.5ms")
        self.addLink(s2, s3, bw=1000, delay="0.5ms")


class TreeTopo(Topo):
    r"""
    Binary tree, depth 2.

             core (s1)
            /          \
        s2               s3
       /   \           /    \
      h1   h2         h3    h4

    Edge links 100 Mbps; aggregation 500 Mbps; core 1 Gbps.
    r"""
    def build(self):
        s1 = self.addSwitch("s1")   # core
        s2 = self.addSwitch("s2")   # aggregation left
        s3 = self.addSwitch("s3")   # aggregation right

        h1 = self.addHost("h1", ip="10.0.1.1/24")
        h2 = self.addHost("h2", ip="10.0.1.2/24")
        h3 = self.addHost("h3", ip="10.0.1.3/24")
        h4 = self.addHost("h4", ip="10.0.1.4/24")

        self.addLink(s1, s2, bw=1000, delay="0.5ms")
        self.addLink(s1, s3, bw=1000, delay="0.5ms")

        self.addLink(s2, h1, bw=100, delay="1ms")
        self.addLink(s2, h2, bw=100, delay="1ms")
        self.addLink(s3, h3, bw=100, delay="1ms")
        self.addLink(s3, h4, bw=100, delay="1ms")


class StarTopo(Topo):
    r"""
    Star: single core switch, 4 hosts.

        h1   h2   h3   h4
          \   |   |   /
               s1
    All links 100 Mbps, 1 ms RTT.
    r"""
    def build(self):
        s1 = self.addSwitch("s1")

        for i in range(1, 5):
            h = self.addHost(f"h{i}", ip=f"10.0.2.{i}/24")
            self.addLink(h, s1, bw=100, delay="1ms")


# ═══════════════════════════════════════════ test runner

def run_ping_test(net, src_name, dst_name):
    """Ping test: returns (packet_loss %, avg_rtt_ms)."""
    src = net.get(src_name)
    dst = net.get(dst_name)
    info(f"\n[PING] {src_name} → {dst_name}\n")
    result = src.cmd(f"ping -c 5 -i 0.2 {dst.IP()}")
    info(result)

    loss = 100.0
    rtt  = None
    for line in result.splitlines():
        if "packet loss" in line:
            loss = float(line.split("%")[0].split()[-1])
        if "rtt min" in line or "round-trip" in line:
            parts = line.split("=")[1].strip().split("/")
            rtt   = float(parts[1])   # avg
    return loss, rtt


def run_iperf_test(net, server_name, client_name, duration=10, parallel=1):
    """
    iperf TCP throughput test.
    Returns throughput in Mbps (float).
    """
    server = net.get(server_name)
    client = net.get(client_name)
    info(f"\n[IPERF] {client_name} → {server_name}  "
         f"(duration={duration}s, parallel={parallel})\n")

    server.cmd("pkill iperf 2>/dev/null; true")
    server.cmd(f"iperf -s -p 5201 &")
    time.sleep(2)

    cmd = (f"iperf -c {server.IP()} -p 5201 -t {duration} "
           f"-P {parallel} -f m")
    out = client.cmd(cmd)
    info(out)
    server.cmd("pkill iperf 2>/dev/null; true")

    # Parse throughput from the SUM line (parallel) or last Bandwidth line
    mbps = 0.0
    for line in out.splitlines():
        if "SUM" in line or ("Mbits/sec" in line and "SUM" not in line):
            try:
                parts = line.split()
                idx   = parts.index("Mbits/sec")
                mbps  = float(parts[idx - 1])
            except (ValueError, IndexError):
                pass
    return mbps


def run_scenario(topo_name, topo_class, controller_ip="127.0.0.1",
                 controller_port=6633, interactive=False):
    r"""
    Build the network, run two scenarios, print a comparison table.
    """
    info(f"\n{'═'*60}\n  Topology: {topo_name.upper()}\n{'═'*60}\n")

    net = Mininet(
        topo       = topo_class(),
        switch     = OVSKernelSwitch,
        controller = None,
        link       = TCLink,
        autoSetMacs= True,
    )

    ctrl = RemoteController("c0", ip=controller_ip, port=controller_port)
    net.addController(ctrl)

    net.start()
    info("\nNode connections:\n")
    dumpNodeConnections(net.hosts)

    info("\nWaiting 3 s for controller to install flow rules…\n")
    time.sleep(5)

    # ── Scenario A: single TCP stream baseline ──────────────────────────
    info("\n── Scenario A: Single TCP stream (h1 → h4) ──\n")
    loss_a, rtt_a   = run_ping_test(net, "h1", "h4" if topo_name != "star" else "h4")
    mbps_a          = run_iperf_test(net, "h4", "h1", duration=8, parallel=1)

    # ── Scenario B: concurrent streams (h1→h4 + h2→h3) ─────────────────
    info("\n── Scenario B: Concurrent TCP streams (h1→h4 AND h2→h3) ──\n")
    h3_name = "h3"
    h2_name = "h2"
    server_b = net.get("h4")
    server_b.cmd("pkill iperf 2>/dev/null; iperf -s -p 5201 &")
    server_c = net.get(h3_name)
    server_c.cmd("pkill iperf 2>/dev/null; iperf -s -p 5202 &")
    time.sleep(0.5)

    c1 = net.get("h1")
    c2 = net.get(h2_name)
    c1.sendCmd(f"iperf -c {server_b.IP()} -p 5201 -t 8 -f m")
    c2.sendCmd(f"iperf -c {server_c.IP()} -p 5202 -t 8 -f m")

    out1 = c1.waitOutput()
    out2 = c2.waitOutput()
    info(f"\nStream h1→h4:\n{out1}")
    info(f"\nStream h2→h3:\n{out2}")
    server_b.cmd("pkill iperf 2>/dev/null; true")
    server_c.cmd("pkill iperf 2>/dev/null; true")

    def parse_mbps(txt):
        for line in txt.splitlines():
            if "Mbits/sec" in line:
                try:
                    parts = line.split()
                    return float(parts[parts.index("Mbits/sec") - 1])
                except (ValueError, IndexError):
                    pass
        return 0.0

    mbps_b1 = parse_mbps(out1)
    mbps_b2 = parse_mbps(out2)

    # ── dump flow tables ─────────────────────────────────────────────────
    info("\n── Flow tables ──\n")
    for sw in net.switches:
        info(f"\n  {sw.name}:\n")
        info(sw.cmd("ovs-ofctl dump-flows " + sw.name) + "\n")

    # ── results summary ──────────────────────────────────────────────────
    info(f"""
╔══════════════════════════════════════════════════════════╗
║  RESULTS  –  {topo_name.upper():<8} topology                        ║
╠══════════════════════════════════════════════════════════╣
║  Scenario A – Single stream  (h1 → h4)                  ║
║    Ping loss  : {loss_a:5.1f}%                                  ║
║    Avg RTT    : {(rtt_a or 0):7.3f} ms                             ║
║    Throughput : {mbps_a:7.2f} Mbps                           ║
╠══════════════════════════════════════════════════════════╣
║  Scenario B – Concurrent streams                         ║
║    h1→h4      : {mbps_b1:7.2f} Mbps                           ║
║    h2→h3      : {mbps_b2:7.2f} Mbps                           ║
║    Combined   : {mbps_b1+mbps_b2:7.2f} Mbps                           ║
╚══════════════════════════════════════════════════════════╝
""")

    if interactive:
        CLI(net)

    net.stop()
    return {
        "topo":        topo_name,
        "loss_a":      loss_a,
        "rtt_a_ms":    rtt_a,
        "mbps_single": mbps_a,
        "mbps_conc_1": mbps_b1,
        "mbps_conc_2": mbps_b2,
    }


# ═══════════════════════════════════════════ entry point

TOPOS = {
    "linear": LinearTopo,
    "tree":   TreeTopo,
    "star":   StarTopo,
}


def main():
    parser = argparse.ArgumentParser(
        description="SDN Bandwidth Measurement – Mininet runner"
    )
    parser.add_argument(
        "--topo",
        choices=list(TOPOS) + ["all"],
        default="linear",
        help="Topology to use (default: linear)",
    )
    parser.add_argument(
        "--controller-ip",
        default="127.0.0.1",
        help="Ryu controller IP (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--controller-port",
        type=int,
        default=6633,
        help="Ryu controller OpenFlow port (default: 6633)",
    )
    parser.add_argument(
        "--interactive",
        action="store_true",
        help="Drop into Mininet CLI after tests",
    )
    args = parser.parse_args()

    setLogLevel("info")

    selected = list(TOPOS.items()) if args.topo == "all" else [(args.topo, TOPOS[args.topo])]

    results = []
    for name, cls in selected:
        r = run_scenario(
            name, cls,
            controller_ip   = args.controller_ip,
            controller_port = args.controller_port,
            interactive     = args.interactive and len(selected) == 1,
        )
        results.append(r)

    if len(results) > 1:
        info("\n\n══════ CROSS-TOPOLOGY COMPARISON ══════\n")
        info(f"{'Topology':<10} {'Single(Mbps)':>14} {'Conc h1→h4(Mbps)':>18} {'Conc h2→h3(Mbps)':>18} {'RTT(ms)':>9}\n")
        info("─" * 75 + "\n")
        for r in results:
            info(
                f"{r['topo']:<10} {r['mbps_single']:>14.2f} "
                f"{r['mbps_conc_1']:>18.2f} {r['mbps_conc_2']:>18.2f} "
                f"{(r['rtt_a_ms'] or 0):>9.3f}\n"
            )


if __name__ == "__main__":
    main()
