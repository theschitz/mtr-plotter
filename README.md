# mtr-plotter

[![CI](https://github.com/theschitz/mtr-plotter/actions/workflows/ci.yml/badge.svg)](https://github.com/theschitz/mtr-plotter/actions/workflows/ci.yml)

Long-running, per-hop latency and packet-loss monitoring with [mtr](https://github.com/traviscross/mtr),
with a report that answers the questions an ISP's support team asks: *how much packet loss, when, and
where along the route does it start?*

Some ISPs ask customers to run [PingPlotter](https://www.pingplotter.com/), often for 24 hours, when
troubleshooting a connection. PingPlotter only runs on Windows and macOS. mtr-plotter gives you the
same kind of measurement on Linux using only `mtr` and Python 3. Nothing else to install. It should
also run on macOS, but that hasn't been tested (see [macOS](#macos)).

![report screenshot](docs/screenshot.png)

## What it does

- Runs mtr in `--raw` mode for as long as you ask (default **24 h**, one probe per hop every
  **2.5 s**, like PingPlotter's defaults) and timestamps every single probe, so nothing is averaged away.
- Checks the setup first, the way ISP instructions ask: warns if you're on **WiFi**, behind a
  **router**, on a **VPN**, or on **battery**, or if the **clock isn't synchronised** (the ISP
  matches the report's times against their own logs), and checks that mtr can actually reach the
  target. The VPN and clock checks only work on Linux.
- **Blocks sleep and idle suspend** during the test (`systemd-inhibit` on Linux, `caffeinate` on
  macOS). Closing a laptop's lid can still suspend it, so leave the lid open.
- Restarts mtr if it crashes and keeps writing to the same log. Ctrl-C stops early and still writes the report.
- **Watches the network link** every 30 s (Linux): link drops, speed and duplex, IP address
  changes and network card errors, plus how much traffic the computer itself is sending and receiving.
  That separates "the cable dropped" and "I was downloading" from a problem on the ISP's side.
- Writes a **self-contained HTML report** (no JavaScript, no external files, works offline and
  as an email attachment):
  - Summary with plain-language hints: destination loss, **which hop the loss starts at**,
    which hops are only rate-limiting ICMP (harmless), outages, latency spikes.
  - A PingPlotter-style **timeline for the destination and for every hop**, with the same time axis
    and latency scale on each (a hop far slower than the destination gets its own scale, and is marked),
    so you can see if a problem at the destination also shows up earlier on the route.
  - A **per-hop table** (sent, loss, avg/min/median/p95/max, last, stdev, jitter).
  - An **hourly loss heatmap** (hours × hops) and hourly destination latency.
  - A list of **outages** (3+ probes in a row lost), and whether your own router stopped answering too.
  - **Link events** marked on every chart, and a chart of the computer's **own traffic** on the same time axis.
  - **Periods without measurements** (computer asleep, or mtr unable to send because the network
    was unreachable), shaded on the charts and kept out of the packet-loss figures.
  - **Route changes** (a hop answering from a different address than before).
  - Your own **label** at the top (`--label "Customer 123456, ticket 7890"`), and the **time zone**
    stated, so the ISP can line the times up with their own logs.
- Also writes `report.txt` (an mtr-style text summary you can paste into an email), `minutes.csv`
  (per-minute stats per hop), and optionally `samples.csv` (every probe).
- Packs everything the ISP needs into **one `.zip`** to attach to your reply (a 24 h test is a few MB).

## Requirements

- `mtr` (`apt install mtr-tiny`, `dnf install mtr`, `pacman -S mtr`, `brew install mtr`). Tested with
  mtr 0.95. Any version whose `--raw` output has `x` (probe sent) lines should work; they were added in mtr 0.87.
- Python 3.8+ (standard library only)

### macOS

Not tested yet. Homebrew's mtr needs root, so run mtr-plotter with `sudo`. On macOS only the
computer's IP address is monitored during the test: link state, speed, errors and traffic need Linux,
and so do the VPN and clock checks.

## Install

```sh
git clone https://github.com/theschitz/mtr-plotter.git
cd mtr-plotter
./mtr-plotter --help
# optional: put it on your PATH
sudo install -m 755 mtr-plotter /usr/local/bin/
```

## Usage

Examples use `mtr-plotter` as if it's on your PATH. If you didn't install it, use `./mtr-plotter`.

```sh
mtr-plotter check ping.sunet.se          # pre-flight checks only (~10 s)
mtr-plotter run   ping.sunet.se          # 24 h test; report is written when it finishes
mtr-plotter run   ping.sunet.se -d 2h    # shorter test
mtr-plotter run   ping.sunet.se -l "Customer 123456, ticket 7890"   # label shown on the report
mtr-plotter report <result-dir>          # rebuild the report, also while a test is still running
```

Each run writes to a new folder like `mtr-plotter-ping.sunet.se-20261205-210000/` (or the folder
given with `-o`, which must not already contain a measurement):

| File          | What it is                                                                  |
|---------------|-----------------------------------------------------------------------------|
| `<folder>.zip`| **Attach this to your reply to the ISP.** Everything below, compressed.     |
| `report.html` | The report. Open it in a browser.                                           |
| `report.txt`  | Text summary: per-hop table, hourly table, outages, gaps, link events.      |
| `minutes.csv` | Per-minute sent/lost/min/avg/max for every hop.                             |
| `raw.log`     | Every mtr `--raw` line and link sample, timestamped. The source for everything. |
| `meta.json`   | Test settings and pre-flight check results.                                 |

### Running for 24 hours without keeping a terminal open

A 24 h test outlives most terminal sessions. Closing the terminal of a plain `mtr-plotter run` stops
the test (the report is still written). To keep it running, use one of these:

```sh
# tmux: detach with Ctrl-b d, reattach with: tmux a -t mtr
tmux new -s mtr 'mtr-plotter run ping.sunet.se -y'

# nohup: progress goes to mtr-plotter.log
nohup mtr-plotter run ping.sunet.se -y > mtr-plotter.log 2>&1 &

# systemd user service: follow with  journalctl --user -u mtr-plotter -f
#                       stop early with  systemctl --user stop mtr-plotter  (the report is still written)
systemd-run --user --unit=mtr-plotter --working-directory="$PWD" mtr-plotter run ping.sunet.se -y
```

User services stop when you log out unless lingering is enabled (`loginctl enable-linger`), so
stay logged in, or enable it if you start the test over SSH.

Peek at progress any time with `mtr-plotter report <result-dir>`.

### Keeping the computer awake

While the test runs, mtr-plotter blocks sleep and idle suspend (`systemd-inhibit` on Linux,
`caffeinate` on macOS), so normally you don't need to change any settings. Two exceptions:

- **Closing a laptop's lid can still suspend it.** By default logind ignores sleep blocks when the
  lid closes (`LidSwitchIgnoreInhibited=yes`, see `man logind.conf`). Leave the lid open.
- **If the pre-flight check says no sleep inhibitor was found**, turn off automatic suspend in your
  desktop's power settings for the duration of the test.

To rule out sleep completely, whatever the desktop does, disable it system-wide for the test and
re-enable it afterwards:

```sh
sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target     # before
sudo systemctl unmask sleep.target suspend.target hibernate.target hybrid-sleep.target   # after
```

### Options

```
run:
  -d, --duration     how long to measure, e.g. 24h, 90m, 1h30m (default: 24h)
  -i, --interval     seconds between probe rounds (default: 2.5)
  -o, --out          result directory
  -n, --no-dns       don't resolve hop names
  -6, --ipv6         use IPv6 (default: IPv4)
  -y, --yes          start even if pre-flight checks warn
  -l, --label "..."  text shown at the top of the report, e.g. customer and ticket number
  --mtr-args "..."   extra mtr arguments, e.g. "--tcp -P 443" or "-s 1400"
  --samples-csv      also write every probe to samples.csv
  --no-report        don't build the report at the end
report:
  -l, --label "..."  set or change the label (saved in meta.json)
  --bucket 1m        chart column width (default: automatic, about 720 columns)
  --samples-csv      also write every probe to samples.csv
  --no-bundle        don't create the .zip
```

## Replacing a PingPlotter test requested by your ISP

| PingPlotter instruction                         | mtr-plotter                                            |
|-------------------------------------------------|--------------------------------------------------------|
| Target `ipv4:ping.sunet.se` (or another host)   | `mtr-plotter run ping.sunet.se` (IPv4 is the default)   |
| Trace interval 2.5 s                            | default `-i 2.5`                                       |
| Focus time "All"                                | the report always covers the whole test                |
| Run for 24 hours                                | default `-d 24h`                                       |
| Connect with a cable directly to the socket     | the pre-flight check warns about WiFi and routers      |
| Disable sleep / power saving                    | sleep is blocked while the test runs (leave a laptop's lid open) |
| Avoid heavy downloads during the test           | your own traffic is recorded and charted               |
| Include customer and case number                | `--label "Customer 123456, ticket 7890"`               |
| File → Export Sample Set (PP2) → All Data       | attach the `.zip` from the result folder               |

PP2 is PingPlotter's own file format, and mtr-plotter can't produce it. Tell your ISP you're on
Linux and send the zip instead. It has the HTML report, a text summary and the raw data. Ask whether
they accept that if you're unsure. A short message you can adapt:

> I use Linux, where PingPlotter isn't available, so I ran the same test with mtr (mtr-plotter):
> 24 hours against ping.sunet.se over IPv4, one probe per hop every 2.5 seconds, with the computer
> connected by cable directly to the socket. The attached zip contains the report (report.html, which
> opens in any browser), a text summary (report.txt) and the raw measurements (raw.log).

<details>
<summary>På svenska</summary>

> Jag använder Linux, där Pingplotter inte finns, så jag har kört motsvarande test med mtr
> (mtr-plotter): 24 timmar mot ping.sunet.se över IPv4, ett paket per hopp var 2,5:e sekund, med
> datorn ansluten med kabel direkt i bredbandsuttaget. Den bifogade zip-filen innehåller rapporten
> (report.html, öppnas i valfri webbläsare), en textsammanfattning (report.txt) och rådata (raw.log).

</details>

## Reading the results

- **Loss only at the destination and every hop before it, starting at hop N** → the problem most
  likely starts at hop N (or the link just before it). The report points this hop out.
- **Loss at one intermediate hop that doesn't show up on later hops** → that router is
  deprioritising replies to mtr's probes (ICMP rate limiting). Usually harmless, and the report says so.
- **Hops that never answer** (`???`) are routers configured not to reply. Not packet loss.
- **Hop 1 losing packets too during an outage** → the problem is local: your cable, network card,
  router, or the first piece of the ISP's equipment.
- High latency at an intermediate hop with normal latency afterwards is the same rate-limiting
  effect, not a slow link.
- **A link event at the same time as an outage** (cable dropped, IP address changed) → the
  connection itself went down. Hop 1 stops answering too.
- **Latency spikes that line up with your own traffic** → a busy line, not necessarily a fault.
- **Shaded periods** are times with no measurements at all. If the reason is "mtr could not run" or
  "network link problem", the connection was down. If it says "computer asleep", it probably was.
- **The destination answering at a different hop number** partway through means the route got
  longer or shorter. The report follows the destination by its address and says when this happened.

Link monitoring reads `/sys/class/net`, so it only works on Linux. Elsewhere the report only tracks
the computer's IP address and says so.

## How it works

mtr-plotter resolves the target once and gives mtr the IP address, so a name with several addresses
(round-robin DNS) is measured against the same host throughout. `mtr --raw` prints one line per event:
`x <hop> <seq>` when a probe is sent, `p <hop> <rtt-µs> <seq>` when a reply arrives, `h <hop> <ip>`
when a hop answers from a new address and `d <hop> <name>` for DNS. mtr-plotter prefixes each line
with the time it arrived and appends it to `raw.log`. A sent probe with no matching
reply counts as lost, and probes sent in the last 10 seconds of a log are ignored because their
replies might still be in flight. The report is built entirely from `raw.log`, so you can rebuild it
any time and anyone can check the numbers.

## raw.log format

`raw.log` is plain text, one event per line. Lines that start with a number are mtr `--raw` output,
prefixed with the time the line arrived (Unix epoch seconds, millisecond precision). Lines that
start with `#` are notes written by mtr-plotter.

An abridged example:

```
# mtr-plotter 0.1.0 start 1796502258.512 target ping.sunet.se 192.36.125.18
# link 1796502258.515 enp3s0 {"ip":"203.0.113.200","oper":"up","carrier":1,...}
# exec 1796502258.520 mtr -4 --raw -i 2.5 -c 34565 192.36.125.18
1796502258.734 x 0 33000
1796502258.737 h 0 192.168.0.1
1796502258.737 h 0 192.168.0.1
1796502258.737 p 0 3257 33000
1796502258.901 d 0 router.lan
...
# mtr-exit 1796502300.100 rc=1 <mtr's error message>
...
# mtr-plotter end 1796588658.512 completed
```

| Line                           | Meaning                                                                                |
|--------------------------------|----------------------------------------------------------------------------------------|
| `<time> x <hop> <seq>`         | A probe was sent to `hop` with sequence number `seq`.                                  |
| `<time> p <hop> <rtt> <seq>`   | The reply to probe `seq` arrived. `rtt` is the round-trip time in **microseconds**.   |
| `<time> h <hop> <ip>`          | `ip` answered at this hop. Written when the hop first answers (mtr prints it twice) and again whenever the answering address changes: a route change, or load balancing. |
| `<time> d <hop> <name>`        | Reverse-DNS name, written once per hop for the address it had then (not written with `--no-dns`). |
| `# mtr-plotter <version> start <time> target <host> <ip>` | The measurement started.                                    |
| `# exec <time> <command>`      | The exact mtr command that was started.                                                |
| `# mtr-exit <time> rc=<n> <error>` | mtr exited before the end of the test and was restarted after 5 s.                 |
| `# link <time> <iface> <json>` | Link sample, every 30 s (see below).                                                   |
| `# mtr-plotter end <time> <reason>` | The measurement ended: `completed`, `stopped by user`, `stopped by SIGTERM`, ...  |

When parsing it yourself:

- **Hops are numbered from 0** (hop 0 is the first router), as in mtr's `--raw` output. mtr's normal
  display, the report and the CSV files number them from 1.
- **A lost probe has no line of its own.** It's an `x` line with no later `p` line carrying the same
  sequence number. Ignore probes sent in the last few seconds of the file: their replies may still
  have been on the way when the log ended.
- **Sequence numbers wrap.** mtr counts from 33000 to 65535 across all hops and then starts again,
  so numbers repeat after 32,536 probes (about every 90 minutes for a 15-hop route at 2.5 s). Match
  each `p` line to the most recent `x` line with that `seq`.
- **The answering address of a probe** is the last `h` line for that hop before its `p` line.
- mtr may also probe a hop or two past the destination. Those hops answer from the destination's
  IP. At any moment mtr-plotter treats the lowest hop answering from the target's IP as the
  destination, so it keeps following the destination if the route changes length.
- Settings for the run (target, resolved IP, interval, interface, label, pre-flight results) are in
  `meta.json`.

Link samples are a JSON object on one line. Fields are left out when the system doesn't provide them
(on macOS only `ip` is present; WiFi has no `speed` or `duplex`):

```
# link 1796503230.672 enp3s0 {"ip":"203.0.113.200","oper":"up","carrier":1,"carrier_changes":1,"speed":1000,"duplex":"full","rx_bytes":23662051801,"tx_bytes":10343392216,"rx_errors":0,"tx_errors":0,"rx_crc_errors":0,"rx_frame_errors":0,"tx_carrier_errors":0}
```

`ip` is the address the computer uses to reach the target. `oper`, `carrier`, `carrier_changes`,
`speed` (Mbit/s) and `duplex` come from `/sys/class/net/<iface>/`, and the byte and error counters
from its `statistics/` folder. The counters are totals since boot: compare consecutive samples to
get rates. `carrier_changes` goes up by 2 each time the link goes down and comes back.

If you'd rather not parse this format, use `minutes.csv` (per-minute stats per hop, always written)
or `samples.csv` (one row per probe: `time,hop,ip,rtt_ms`, with an empty `rtt_ms` for a lost probe;
`ip` is the address that answered most often at that hop, not necessarily for that probe),
which you get with `--samples-csv` or later with `mtr-plotter report <dir> --samples-csv`.

## Development

The tests build reports from synthetic `raw.log` files that behave like real mtr output, so they
need neither network access nor mtr:

```sh
python3 -m unittest discover -s tests -v
```

CI runs them on Python 3.8 and the latest Python 3 for every push and pull request.

## License

[MIT](LICENSE)
