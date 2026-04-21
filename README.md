# SDN Bandwidth Measurement and Analysis (Problem 10)

**Course**: SDN Mininet-based Simulation Project  
**Topic**: Measure and compare bandwidth across different network configurations

---

## Problem Statement

This project implements an SDN-based solution to measure, compare, and analyze **bandwidth across three distinct network topologies** using:

- **Mininet** for network emulation  
- **Ryu** OpenFlow 1.3 controller for centralized forwarding and live statistics collection  
- **iperf** for throughput measurement  
- **Wireshark / OVS flow dumps** for flow-table verification

### Objectives

1. Build three topologies — *Linear*, *Tree*, and *Star* — with configurable link bandwidth caps  
2. Install per-flow forwarding rules via a learning-switch controller  
3. Poll per-flow and per-port byte counters every 2 seconds, compute real-time **Mbps throughput**  
4. Compare bandwidth under two scenarios: single stream vs concurrent streams  
5. Expose live metrics via a REST endpoint (`GET /stats/bandwidth`)

---

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                     Ryu Controller                          │
│  ┌──────────────┐   ┌──────────────┐   ┌────────────────┐  │
│  │ Learning     │   │ Stats Poller │   │ REST API       │  │
│  │ Switch Logic │   │ (2 s loop)   │   │ /stats/bdwidth │  │
│  └──────┬───────┘   └──────┬───────┘   └────────────────┘  │
│         │  packet_in       │ OFPFlowStatsRequest            │
└─────────┼──────────────────┼─────────────────────────────── ┘
          │  OpenFlow 1.3    │
    ┌─────▼──────────────────▼──────────────────────┐
    │           Mininet Virtual Network              │
    │  OVS switches ↔ TCLink (bw + delay capped)    │
    │  h1, h2, h3, h4  (iperf client / server)      │
    └───────────────────────────────────────────────┘
```

### Controller Logic (packet_in flow)

```
PacketIn received
   │
   ├─ Learn: mac_to_port[dpid][src] = in_port
   │
   ├─ dst in mac_to_port?
   │       YES → install unicast rule (priority 10, idle_timeout 30 s)
   │              send packet via unicast
   │       NO  → flood (OFPP_FLOOD)
   │
   └─ Stats poller thread (every 2 s):
         OFPFlowStatsRequest → compute Δbytes/Δt → Mbps
         OFPPortStatsRequest → log TX/RX counters
```

---

## Repository Structure

```
sdn_bandwidth_project/
├── controller/
│   └── bandwidth_controller.py   # Ryu controller (learning switch + stats)
├── topology/
│   └── topology_builder.py       # Mininet topologies + iperf test runner
├── tests/
│   └── test_bandwidth.py         # Unit + integration tests
├── docs/
│   └── screenshots/              # Wireshark captures, flow-table dumps
└── README.md
```

---

## Setup and Execution

### Prerequisites

| Dependency | Version | Install |
|------------|---------|---------|
| Ubuntu / Debian Linux | 20.04+ | — |
| Python | 3.8+ | `apt install python3` |
| Mininet | 2.3+ | `apt install mininet` |
| Open vSwitch | 2.13+ | `apt install openvswitch-switch` |
| Ryu | 4.34+ | `pip install ryu` |
| iperf | 2.x | `apt install iperf` |
| Wireshark (optional) | any | `apt install wireshark` |

### Step 1 — Start the Ryu Controller

```bash
# Terminal 1
cd controller/
ryu-manager bandwidth_controller.py --observe-links
```

Expected output:
```
BandwidthController started  (poll every 2s)
Switch 0x0000000000000001 connected; table-miss installed
```

### Step 2 — Launch a Topology

```bash
# Terminal 2  (needs root)
cd topology/

# Single topology
sudo python3 topology_builder.py --topo linear

# Drop into Mininet CLI after tests
sudo python3 topology_builder.py --topo tree --interactive

# Run ALL three topologies sequentially and compare
sudo python3 topology_builder.py --topo all
```

### Step 3 — Run the Test Suite

```bash
# Unit tests only (no root needed)
python3 tests/test_bandwidth.py

# Unit + integration tests (requires Mininet + running controller)
sudo python3 tests/test_bandwidth.py --integration
```

---

## Topologies

### 1. Linear — `--topo linear`

```
h1 ──100Mbps── s1 ──1Gbps── s2 ──1Gbps── s3 ──100Mbps── h4
               │                    │
              h2                   h3
           100Mbps               100Mbps
```

*Bottleneck*: access links (100 Mbps).  
*Expected single-stream throughput*: ~94 Mbps (CPU overhead aside).

### 2. Tree — `--topo tree`

```
              s1 (core, 1 Gbps)
             /                \
      s2 (500 Mbps)      s3 (500 Mbps)
      /        \          /        \
    h1(100)  h2(100)   h3(100)  h4(100)
```

*Bottleneck*: When h1→h4 and h2→h3 run concurrently, both streams share the s1 uplink.  
*Expected*: Each stream ~47 Mbps (halved due to contention).

### 3. Star — `--topo star`

```
   h1   h2   h3   h4
     \   |   |   /
          s1
    (all links 100 Mbps)
```

*Bottleneck*: All traffic traverses a single switch.  
*Expected*: High intra-switch throughput; near line-rate since switch handles all forwarding.

---

## Test Scenarios

### Scenario A — Single TCP Stream (Baseline)

```bash
# Automatically run by topology_builder.py
# Manual reproduction:
mininet> h4 iperf -s -p 5201 &
mininet> h1 iperf -c 10.0.0.4 -p 5201 -t 10 -f m
```

Validates:
- Forwarding rules are installed correctly  
- Unicast path is learned after first ARP/ICMP exchange  
- No packet loss after flow rules are installed

### Scenario B — Concurrent TCP Streams (Contention Test)

```bash
mininet> h4 iperf -s -p 5201 &
mininet> h3 iperf -s -p 5202 &
mininet> h1 iperf -c 10.0.0.4 -p 5201 -t 8 -f m &
mininet> h2 iperf -c 10.0.0.3 -p 5202 -t 8 -f m
```

Validates:
- Bandwidth is shared fairly on contended links (tree topology)  
- SDN controller installs separate rules for each flow  
- Sum throughput is bounded by the bottleneck link capacity

---

## Expected Output

### Controller Terminal (during iperf)

```
─── Flow stats  dpid=0x1  Δt=2.00s ───
  flow 00:00:00:00:00:01→00:00:00:00:00:04 (in:1)   bytes= 23562240  Δbytes= 23562240  94.2490 Mbps
  flow 00:00:00:00:00:04→00:00:00:00:00:01 (in:4)   bytes=    45000  Δbytes=    45000   0.1800 Mbps
  port   1  tx=1421 B  rx=23562240 B  tx_pkt=10  rx_pkt=15810
```

### Topology Script Terminal

```
╔══════════════════════════════════════════════════════════╗
║  RESULTS  –  LINEAR   topology                          ║
╠══════════════════════════════════════════════════════════╣
║  Scenario A – Single stream  (h1 → h4)                  ║
║    Ping loss  :   0.0%                                  ║
║    Avg RTT    :   2.234 ms                              ║
║    Throughput :   94.23 Mbps                            ║
╠══════════════════════════════════════════════════════════╣
║  Scenario B – Concurrent streams                         ║
║    h1→h4      :   47.12 Mbps                            ║
║    h2→h3      :   46.89 Mbps                            ║
║    Combined   :   94.01 Mbps                            ║
╚══════════════════════════════════════════════════════════╝
```

### Cross-Topology Comparison (--topo all)

| Topology | Single (Mbps) | Conc h1→h4 | Conc h2→h3 | RTT (ms) |
|----------|:-------------:|:----------:|:----------:|:--------:|
| linear   |  ~94          |  ~47       |  ~47       |  ~2.2    |
| tree     |  ~94          |  ~47       |  ~47       |  ~1.8    |
| star     |  ~94          |  ~94\*     |  ~94\*     |  ~1.2    |

\*Star: h1→h4 and h2→h3 don't share a bottleneck — both flows get near line-rate simultaneously.

---

## Live Bandwidth REST API

While the controller is running:

```bash
curl http://127.0.0.1:8080/stats/bandwidth | python3 -m json.tool
```

Sample response:

```json
{
  "timestamp": 1718000412.3,
  "bandwidth_mbps": {
    "1": {
      "00:00:00:00:00:01→00:00:00:00:00:04 (in:1)": 94.2490,
      "00:00:00:00:00:04→00:00:00:00:00:01 (in:4)": 0.1800
    }
  },
  "port_stats": {
    "1": {
      "1": { "tx_bytes": 1421, "rx_bytes": 23562240, ... }
    }
  }
}
```

---

## Proof of Execution

### Flow Table Dump (after h1 pings h4)

```
# ovs-ofctl dump-flows s1
NXST_FLOW reply (xid=0x4):
 cookie=0x0, priority=0, actions=CONTROLLER:65535          ← table-miss
 cookie=0x0, priority=10, in_port=1, dl_src=00:00:00:00:00:01,
   dl_dst=00:00:00:00:00:04, actions=output:2              ← unicast rule
```

### Wireshark Capture

Filter: `openflow_v4` — observe PacketIn (controller), FlowMod (switch), and StatsReply (monitoring) messages.

> Screenshots of actual Wireshark captures and iperf output logs are in `docs/screenshots/`.

---

## SDN Concepts Demonstrated

| Concept | Where |
|---------|-------|
| Controller–switch interaction | `packet_in_handler` installs FlowMod on every new flow |
| Match–action rules | Match: `(in_port, eth_src, eth_dst)` → Action: `output(port)` |
| Table-miss rule | Priority-0 wildcard forwards to controller |
| Flow statistics | `OFPFlowStatsRequest` → Δbytes/Δt → Mbps |
| Port statistics | `OFPPortStatsRequest` → TX/RX byte/packet counters |
| Topology effect on bandwidth | Linear vs Tree vs Star show different contention profiles |

---

## References

1. Open Networking Foundation, *OpenFlow Switch Specification v1.3.5*, ONF TS-020, 2015.  
2. B. Lantz, B. Heller, N. McKeown, "A Network in a Laptop: Rapid Prototyping for Software-Defined Networks," *ACM HotNets IX*, 2010.  
3. Ryu SDN Framework documentation — <https://ryu.readthedocs.io/>  
4. Mininet documentation — <http://mininet.org/walkthrough/>  
5. iperf2 manual — <https://iperf.fr/iperf-doc.php>  
6. Open vSwitch `ovs-ofctl` reference — <https://www.openvswitch.org/support/dist-docs/ovs-ofctl.8.txt>
