#!/usr/bin/env python3
"""
SDN Bandwidth Measurement – Validation & Regression Tests (Problem 10)
=======================================================================
Runs lightweight checks without a real Mininet environment so the
test suite can be exercised in CI.  When Mininet IS available the
'integration' tests run against the live topology.

Run:
    python3 tests/test_bandwidth.py          # unit tests only
    sudo python3 tests/test_bandwidth.py -i  # + integration tests
"""

import sys
import time
import unittest
import argparse

# ──────────────────────────────────────────── unit tests

class TestThroughputMath(unittest.TestCase):
    """Verify the core Mbps formula used in bandwidth_controller.py."""

    def _mbps(self, delta_bytes, delta_t):
        return (delta_bytes * 8) / (delta_t * 1_000_000)

    def test_10_mb_in_1_second(self):
        result = self._mbps(10_000_000, 1.0)
        self.assertAlmostEqual(result, 80.0, places=3)

    def test_zero_delta(self):
        result = self._mbps(0, 1.0)
        self.assertEqual(result, 0.0)

    def test_100_mbps_link(self):
        # 100 Mbps = 12.5 MB/s → 12 500 000 bytes in 1 s
        result = self._mbps(12_500_000, 1.0)
        self.assertAlmostEqual(result, 100.0, places=3)

    def test_fractional_interval(self):
        result = self._mbps(1_000_000, 0.5)
        self.assertAlmostEqual(result, 16.0, places=3)


class TestIperfOutputParser(unittest.TestCase):
    """Parse the throughput from realistic iperf output snippets."""

    SINGLE_STREAM = """\
------------------------------------------------------------
Client connecting to 10.0.0.4, TCP port 5201
TCP window size: 85.3 KByte (default)
------------------------------------------------------------
[  3] local 10.0.0.1 port 49152 connected with 10.0.0.4 port 5201
[ ID] Interval       Transfer     Bandwidth
[  3]  0.0-10.0 sec   113 MBytes  94.7 Mbits/sec
"""

    PARALLEL = """\
[  3]  0.0-10.0 sec  56.0 MBytes  46.9 Mbits/sec
[  4]  0.0-10.0 sec  55.8 MBytes  46.7 Mbits/sec
[SUM]  0.0-10.0 sec   112 MBytes  93.7 Mbits/sec
"""

    def _parse(self, txt):
        mbps = 0.0
        for line in txt.splitlines():
            if "Mbits/sec" in line:
                try:
                    parts = line.split()
                    mbps  = float(parts[parts.index("Mbits/sec") - 1])
                except (ValueError, IndexError):
                    pass
        return mbps

    def test_single_stream(self):
        self.assertAlmostEqual(self._parse(self.SINGLE_STREAM), 94.7)

    def test_sum_line_wins(self):
        # SUM line is the last Mbits/sec match → should return 93.7
        self.assertAlmostEqual(self._parse(self.PARALLEL), 93.7)


class TestTopologyClasses(unittest.TestCase):
    """Smoke-test the topology class instantiation (no Mininet needed)."""

    def test_import(self):
        sys.path.insert(0, "topology")
        try:
            from topology_builder import LinearTopo, TreeTopo, StarTopo
            self.assertTrue(True)
        except ImportError as e:
            self.skipTest(f"Could not import topology: {e}")

    def test_linear_topo_hosts(self):
        sys.path.insert(0, "topology")
        try:
            from topology_builder import LinearTopo
            topo = LinearTopo()
            hosts = topo.hosts()
            self.assertEqual(len(hosts), 4)
        except ImportError:
            self.skipTest("Mininet not available")

    def test_tree_topo_hosts(self):
        sys.path.insert(0, "topology")
        try:
            from topology_builder import TreeTopo
            topo = TreeTopo()
            self.assertEqual(len(topo.hosts()), 4)
        except ImportError:
            self.skipTest("Mininet not available")

    def test_star_topo_hosts(self):
        sys.path.insert(0, "topology")
        try:
            from topology_builder import StarTopo
            topo = StarTopo()
            self.assertEqual(len(topo.hosts()), 4)
        except ImportError:
            self.skipTest("Mininet not available")


# ──────────────────────────────────────────── integration tests

class IntegrationTests(unittest.TestCase):
    """
    Run against a live Mininet + Ryu environment.
    Only executed when --integration flag is passed.
    """

    def setUp(self):
        try:
            from mininet.net import Mininet
            from mininet.node import RemoteController, OVSKernelSwitch
            from mininet.link import TCLink
        except ImportError:
            self.skipTest("Mininet not installed")

        sys.path.insert(0, "topology")
        from topology_builder import LinearTopo

        from mininet.net import Mininet
        from mininet.node import RemoteController, OVSKernelSwitch
        from mininet.link import TCLink
        from mininet.log import setLogLevel
        setLogLevel("warning")

        self.net = Mininet(
            topo       = LinearTopo(),
            switch     = OVSKernelSwitch,
            controller = None,
            link       = TCLink,
            autoSetMacs= True,
        )
        ctrl = RemoteController("c0", ip="127.0.0.1", port=6633)
        self.net.addController(ctrl)
        self.net.start()
        time.sleep(3)

    def tearDown(self):
        if hasattr(self, "net"):
            self.net.stop()

    def test_h1_can_ping_h4(self):
        h1 = self.net.get("h1")
        h4 = self.net.get("h4")
        loss = self.net.ping([h1, h4])
        self.assertEqual(loss, 0.0, "Packet loss should be 0% for h1→h4")

    def test_iperf_throughput_above_50mbps(self):
        """Single TCP stream should achieve > 50 Mbps on a 100 Mbps link."""
        h1 = self.net.get("h1")
        h4 = self.net.get("h4")
        h4.cmd("iperf -s -p 5201 &")
        time.sleep(0.5)
        out  = h1.cmd(f"iperf -c {h4.IP()} -p 5201 -t 5 -f m")
        h4.cmd("pkill iperf")
        mbps = 0.0
        for line in out.splitlines():
            if "Mbits/sec" in line:
                try:
                    parts = line.split()
                    mbps  = float(parts[parts.index("Mbits/sec") - 1])
                except (ValueError, IndexError):
                    pass
        self.assertGreater(mbps, 50.0,
            f"Expected > 50 Mbps, got {mbps:.2f} Mbps")

    def test_flow_rules_installed(self):
        """After ping, OVS switches should have at least one non-default flow."""
        h1 = self.net.get("h1")
        h4 = self.net.get("h4")
        h1.cmd(f"ping -c 2 {h4.IP()}")
        time.sleep(1)
        for sw in self.net.switches:
            out = sw.cmd(f"ovs-ofctl dump-flows {sw.name}")
            n_flows = sum(1 for l in out.splitlines() if "cookie=" in l)
            self.assertGreater(n_flows, 1,
                f"{sw.name}: expected > 1 flow rule, got {n_flows}")


# ──────────────────────────────────────────── entry point

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("-i", "--integration", action="store_true",
                        help="Also run integration tests (requires Mininet + controller)")
    args, remaining = parser.parse_known_args()

    suite = unittest.TestLoader().loadTestsFromTestCase(TestThroughputMath)
    suite.addTests(unittest.TestLoader().loadTestsFromTestCase(TestIperfOutputParser))
    suite.addTests(unittest.TestLoader().loadTestsFromTestCase(TestTopologyClasses))

    if args.integration:
        suite.addTests(unittest.TestLoader().loadTestsFromTestCase(IntegrationTests))

    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
