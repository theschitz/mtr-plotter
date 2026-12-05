"""Tests for mtr-plotter, run against synthetic raw.log files that mimic real `mtr --raw` output.

    python3 -m unittest discover -s tests -v

No network access or mtr installation is needed. Set MTR_PLOTTER to test another copy of the script.
"""

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import random
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile

SCRIPT = os.environ.get("MTR_PLOTTER") or os.path.join(os.path.dirname(__file__), os.pardir, "mtr-plotter")
SCRIPT = os.path.abspath(SCRIPT)


def load_module():
    loader = importlib.machinery.SourceFileLoader("mtr_plotter", SCRIPT)
    spec = importlib.util.spec_from_loader("mtr_plotter", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


mp = load_module()

START = 1764900000.0  # 2025-12-05 02:00 UTC
ROUTE = ["192.168.1.1", "198.51.100.1", "198.51.100.2", "203.0.113.9", "192.0.2.10"]


class LogBuilder:
    """Writes a raw.log the way mtr-plotter records real mtr --raw output.

    Like real mtr: probes of one round are spread across the interval, sequence numbers run
    33000-65535 and wrap, and an `h` line is printed only when a hop answers from a new address
    (twice the first time an address is seen)."""

    def __init__(self, target_ip=ROUTE[-1], interval=2.5, start=START):
        self.target_ip, self.interval, self.start = target_ip, interval, start
        self.lines = [f"# mtr-plotter 0.1.0 start {start:.3f} target test.example {target_ip}"]
        self.seq = 33000
        self.cur = {}
        self.seen = set()

    def round(self, t, route, lost=(), rtt=None):
        """One probe per hop. `route` lists the answering IP per hop (None = never answers),
        `lost` holds hop indexes whose probe gets no reply, `rtt(hop)` gives milliseconds."""
        step = self.interval / len(route)
        for hop, ip in enumerate(route):
            ts = t + hop * step
            seq = self.seq
            self.seq = 33000 if self.seq >= 65535 else self.seq + 1
            self.lines.append(f"{ts:.3f} x {hop} {seq}")
            if ip is None or hop in lost:
                continue
            if self.cur.get(hop) != ip:
                for _ in range(1 if (hop, ip) in self.seen else 2):
                    self.lines.append(f"{ts + 0.005:.3f} h {hop} {ip}")
                self.cur[hop] = ip
                self.seen.add((hop, ip))
            ms = rtt(hop) if rtt else 1.0 + 3 * hop
            self.lines.append(f"{ts + 0.01:.3f} p {hop} {int(ms * 1000)} {seq}")

    def rounds(self, first, count, route=ROUTE, lost=(), rtt=None):
        for i in range(first, first + count):
            self.round(self.start + i * self.interval, route, lost, rtt)

    def comment(self, text):
        self.lines.append(text)

    def write(self, directory, **meta):
        with open(os.path.join(directory, "raw.log"), "w") as f:
            f.write("\n".join(self.lines) + "\n")
        m = {"target": "test.example", "target_ip": self.target_ip, "family": 4,
             "interval_s": self.interval, "start": self.start, "interface": "eth0",
             "interface_kind": "wired", "gateway": "203.0.113.1", "gateway_private": False,
             "preflight": []}
        m.update(meta)
        with open(os.path.join(directory, "meta.json"), "w") as f:
            json.dump(m, f)
        return m


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def analyse(self, log, **meta):
        m = log.write(self.dir, **meta)
        a = mp.Analysis(m)
        a.load(os.path.join(self.dir, "raw.log"))
        a.finish()
        return a

    def report(self, log, **kwargs):
        log.write(self.dir)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = mp.build_report(self.dir, **kwargs)
        return rc

    def read(self, name):
        with open(os.path.join(self.dir, name), encoding="utf-8") as f:
            return f.read()

    @staticmethod
    def dest(a):
        return a.stats[a.hop_list[-1].idx]


class TestLossAndRoute(Base):
    def test_clean_run(self):
        log = LogBuilder()
        log.rounds(0, 200)
        a = self.analyse(log)
        self.assertEqual([h.idx for h in a.hop_list], [0, 1, 2, 3, 4])
        self.assertTrue(a.dest_reached)
        self.assertEqual(self.dest(a)["loss"], 0)
        self.assertEqual(mp.find_outages(a.hop_list[-1], a.interval, a.gap_step), [])
        self.assertEqual(a.gaps, [])

    def test_sequence_wrap_does_not_create_loss(self):
        log = LogBuilder()
        log.rounds(0, 7000)  # 35,000 probes: more than the 32,536 sequence numbers mtr cycles through
        self.assertLess(log.seq, 40000, "the builder should have wrapped")
        a = self.analyse(log)
        for h in a.hop_list:
            self.assertEqual(a.stats[h.idx]["loss"], 0, f"hop {h.idx + 1}")

    def test_loss_origin_ignores_rate_limited_hop(self):
        rnd = random.Random(1)
        log = LogBuilder()
        for i in range(2000):
            lost = set()
            if rnd.random() < 0.3:
                lost.add(1)  # hop 2 only rate-limits
            if rnd.random() < 0.05:
                lost.update({2, 3, 4})  # real loss from hop 3 onwards
            log.round(log.start + i * log.interval, ROUTE, lost)
        notes = " ".join(t for _, t in mp.interpret(self.analyse(log)))
        self.assertIn("Loss first appears at hop 3", notes)
        self.assertIn("Hop 2 shows more loss than the destination", notes)

    def test_loss_only_at_destination(self):
        log = LogBuilder()
        for i in range(1000):
            log.round(log.start + i * log.interval, ROUTE, {4} if i % 20 == 0 else ())
        notes = " ".join(t for _, t in mp.interpret(self.analyse(log)))
        self.assertIn("only at the destination itself (hop 5)", notes)

    def test_primary_ip_is_the_one_with_most_replies(self):
        log = LogBuilder()
        log.rounds(0, 2)
        log.rounds(2, 100, route=ROUTE[:2] + ["198.51.100.99"] + ROUTE[3:])
        s = self.analyse(log).stats[2]
        self.assertEqual(s["ip"], "198.51.100.99")
        self.assertEqual(s["other_ips"], ["198.51.100.2"])

    def test_destination_followed_when_route_gets_longer(self):
        longer = ROUTE[:4] + ["198.51.100.50", ROUTE[4]]
        rtt = lambda hop: {4: 14.0, 5: 14.0}.get(hop, 1.0 + 3 * hop)
        rtt_longer = lambda hop: {4: 60.0, 5: 14.0}.get(hop, 1.0 + 3 * hop)  # new router is slow
        log = LogBuilder()
        log.rounds(0, 400, rtt=rtt)
        log.rounds(400, 600, route=longer, rtt=rtt_longer)
        a = self.analyse(log)
        d = self.dest(a)
        self.assertEqual(a.dest_hops, [4, 5])
        self.assertEqual(a.hop_list[-1].idx, 5)  # shown where it answered most of the time
        self.assertLess(d["max"], 20, "the slow router must not be counted as the destination")
        self.assertEqual(d["loss"], 0)
        notes = " ".join(t for _, t in mp.interpret(a))
        self.assertIn("route changed length", notes)

    def test_destination_never_reached(self):
        log = LogBuilder(target_ip="192.0.2.99")
        log.rounds(0, 100)
        a = self.analyse(log)
        self.assertFalse(a.dest_reached)
        self.assertIn("never answered", mp.interpret(a)[0][1])

    def test_silent_hop(self):
        log = LogBuilder()
        log.rounds(0, 100, route=ROUTE[:3] + [None] + ROUTE[4:])
        a = self.analyse(log)
        self.assertEqual(a.stats[3]["recv"], 0)
        self.assertEqual(self.dest(a)["loss"], 0)
        notes = " ".join(t for _, t in mp.interpret(a))
        self.assertIn("Hop 4 never answered", notes)


class TestOutagesAndGaps(Base):
    def test_outage(self):
        log = LogBuilder()
        log.rounds(0, 100)
        log.rounds(100, 16, lost={0, 1, 2, 3, 4})
        log.rounds(116, 100)
        a = self.analyse(log)
        outages = mp.find_outages(a.hop_list[-1], a.interval, a.gap_step)
        self.assertEqual(len(outages), 1)
        start, end, n = outages[0]
        self.assertEqual(n, 16)
        self.assertAlmostEqual(end - start, 16 * 2.5, places=1)

    def test_outage_with_long_interval(self):
        log = LogBuilder(interval=20)
        log.rounds(0, 30)
        log.rounds(30, 10, lost={0, 1, 2, 3, 4})
        log.rounds(40, 30)
        a = self.analyse(log, interval_s=20)
        self.assertEqual(len(mp.find_outages(a.hop_list[-1], a.interval, a.gap_step)), 1)

    def test_sleep_gap_is_not_packet_loss(self):
        log = LogBuilder()
        log.rounds(0, 500)
        log.rounds(500, 2, lost={0, 1, 2, 3, 4})  # probes in flight when the laptop suspended
        log.rounds(1000, 500)  # resumed 20 minutes later
        a = self.analyse(log)
        self.assertEqual(len(a.gaps), 1)
        self.assertFalse(a.gaps[0][3], "a pause without errors is not a network problem")
        for h in a.hop_list:
            self.assertEqual(a.stats[h.idx]["loss"], 0, f"hop {h.idx + 1}")

    def test_network_failure_until_the_end_is_reported(self):
        log = LogBuilder()
        log.rounds(0, 500)
        t = log.start + 500 * log.interval
        for i in range(200):  # mtr keeps failing for the rest of the test
            log.comment(f"# mtr-exit {t + i * 6:.3f} rc=1 mtr: udp socket connect failed: Network is unreachable")
        a = self.analyse(log)
        self.assertEqual(len(a.gaps), 1)
        g0, g1, reason, network = a.gaps[0]
        self.assertTrue(network)
        self.assertIn("Network is unreachable", reason)
        self.assertGreater(g1 - g0, 1000)
        notes = " ".join(t for _, t in mp.interpret(a))
        self.assertIn("could not measure at all", notes)


class TestLink(Base):
    def link(self, log, t, **fields):
        base = {"ip": "203.0.113.200", "oper": "up", "carrier": 1, "carrier_changes": 1, "speed": 1000,
                "duplex": "full", "rx_bytes": 0, "tx_bytes": 0, "rx_errors": 0, "tx_errors": 0,
                "rx_crc_errors": 0, "rx_frame_errors": 0, "tx_carrier_errors": 0}
        base.update(fields)
        log.comment(f"# link {t:.3f} eth0 {json.dumps(base)}")

    def test_link_events_and_traffic(self):
        log = LogBuilder()
        log.rounds(0, 100)
        t = log.start
        self.link(log, t)
        self.link(log, t + 30, rx_bytes=30 * 10**6 // 8 * 8)  # 8 Mbit/s for 30 s
        self.link(log, t + 60, rx_bytes=30 * 10**6, carrier_changes=3, rx_crc_errors=5, rx_errors=5)
        self.link(log, t + 90, rx_bytes=30 * 10**6, carrier_changes=3, rx_crc_errors=5, rx_errors=5,
                  ip="203.0.113.201")
        a = self.analyse(log)
        kinds = [ev[2] for ev in a.link_events]
        self.assertEqual(sorted(kinds), ["carrier", "errors", "ip"])
        self.assertIn("5 rx crc errors", next(ev[3] for ev in a.link_events if ev[2] == "errors"))
        self.assertAlmostEqual(a.traffic[0][2], 8e6, delta=1)
        self.assertTrue(a.link_full)

    def test_ip_only_link_samples_are_not_reported_as_full_monitoring(self):
        log = LogBuilder()
        log.rounds(0, 100)
        for i in range(4):  # what macOS records: only the address
            log.comment(f'# link {log.start + 30 * i:.3f} en0 {{"ip":"192.168.1.20"}}')
        self.assertEqual(self.report(log, bundle=False), 0)
        html = self.read("report.html")
        self.assertIn("Only the computer's IP address was checked", html)
        self.assertNotIn("No link events", html)
        self.assertIn("link state not monitored on this system", self.read("report.txt"))


class TestReport(Base):
    def test_outputs_and_bundle(self):
        log = LogBuilder()
        log.rounds(0, 300)
        self.assertEqual(self.report(log), 0)
        for name in ("report.html", "report.txt", "minutes.csv"):
            self.assertTrue(os.path.getsize(os.path.join(self.dir, name)) > 0, name)
        zip_name = os.path.basename(self.dir) + ".zip"
        with zipfile.ZipFile(os.path.join(self.dir, zip_name)) as z:
            names = sorted(os.path.basename(n) for n in z.namelist())
        self.assertEqual(names, ["meta.json", "minutes.csv", "raw.log", "report.html", "report.txt"])

    def test_html_escapes_hostnames(self):
        log = LogBuilder()
        log.rounds(0, 1)
        log.comment(f"{log.start + 1:.3f} d 2 <script>alert(1)</script>")  # reverse DNS is untrusted
        log.rounds(1, 50)
        self.assertEqual(self.report(log, bundle=False), 0)
        html = self.read("report.html")
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_label_in_reports(self):
        log = LogBuilder()
        log.rounds(0, 50)
        self.assertEqual(self.report(log, bundle=False, label="Customer 1 <x>"), 0)
        self.assertIn("Customer 1 &lt;x&gt;", self.read("report.html"))
        self.assertIn("Label       : Customer 1 <x>", self.read("report.txt"))

    def test_hour_with_total_loss_is_shown_as_loss(self):
        log = LogBuilder()
        hour = int(3600 / log.interval)
        log.rounds(0, hour)
        log.rounds(hour, hour, lost={4})
        log.rounds(2 * hour, hour)
        self.assertEqual(self.report(log, bundle=False), 0)
        html = self.read("report.html")
        self.assertIn("<td class='r'>100.0%</td>", html)
        self.assertNotIn("<td class='sub'>–</td>", html)

    def test_no_probes_at_all(self):
        log = LogBuilder()
        log.comment(f"# mtr-exit {log.start + 1:.3f} rc=1 mtr: udp socket connect failed: Network is unreachable")
        log.write(self.dir)
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            self.assertEqual(mp.build_report(self.dir), 1)
        self.assertIn("mtr never managed to send a probe", err.getvalue())
        self.assertIn("Network is unreachable", err.getvalue())

    def test_report_on_too_little_data(self):
        log = LogBuilder()
        log.rounds(0, 2)
        log.write(self.dir)
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            self.assertEqual(mp.build_report(self.dir), 1)
        self.assertIn("not enough data", err.getvalue())


@unittest.skipUnless(hasattr(time, "tzset"), "needs time.tzset (Unix)")
class TestTimeZones(Base):
    def setUp(self):
        super().setUp()
        self._tz = os.environ.get("TZ")
        os.environ["TZ"] = "Europe/Stockholm"
        time.tzset()

    def tearDown(self):
        if self._tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self._tz
        time.tzset()
        super().tearDown()

    def test_hour_labels_unambiguous_across_dst_change(self):
        start = 1761433200.0  # 2025-10-26 01:00 CEST; clocks go back at 03:00 CEST
        log = LogBuilder(start=start)
        log.rounds(0, int(4 * 3600 / log.interval))
        a = self.analyse(log, start=start)
        labels = [mp.hour_label(t, a) for t, _ in mp.hourly(a.hop_list[-1], a.t0, a.t1)]
        self.assertEqual(len(labels), len(set(labels)), labels)
        self.assertIn("+0200", labels[0])
        self.assertIn("+0100", labels[-1])
        self.assertIn("CEST", mp.tz_desc(a.t0, a.t1))


class TestCommandLine(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, SCRIPT] + list(args), capture_output=True, text=True)

    def test_parse_duration(self):
        self.assertEqual(mp.parse_duration("24h"), 86400)
        self.assertEqual(mp.parse_duration("1h30m"), 5400)
        self.assertEqual(mp.parse_duration("90"), 90)
        with self.assertRaises(Exception):
            mp.parse_duration("soon")

    def test_rejects_bad_numbers(self):
        for args in (["run", "x", "-i", "nan"], ["run", "x", "-i", "0"], ["run", "x", "-d", "0"],
                     ["report", "somewhere", "--bucket", "0"]):
            r = self.run_cli(*args)
            self.assertEqual(r.returncode, 2, args)
            self.assertIn("error", r.stderr)

    def test_version(self):
        r = self.run_cli("--version")
        self.assertEqual(r.returncode, 0)
        self.assertIn(mp.VERSION, r.stdout)


if __name__ == "__main__":
    unittest.main()
