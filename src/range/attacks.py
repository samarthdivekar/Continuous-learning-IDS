"""The War Room range's machines and its menu of pre-scripted attacks.

Attacks are fixed templates: the Attacker page picks one by id and cannot pass a command or a target.
Every target is still re-checked by guard.check_target when the command is built.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from src.range.guard import check_container, check_target

NET = "gnnids-warroom"
IMAGE = "gnnids-warroom"
SITE = "war-room"

WEB, SSH = "10.89.0.10", "10.89.0.11"
FILES = ["10.89.0.12", "10.89.0.13", "10.89.0.14"]
SERVERS = [WEB, SSH, *FILES]                       # each captures its own traffic: the IDS's sensors
WORKSTATIONS = [f"10.89.0.{i}" for i in range(21, 29)]     # eight office machines
ATTACKER = "10.89.0.100"
BOTS = ["10.89.0.101", "10.89.0.102", "10.89.0.103"]
COMPROMISED = "10.89.0.29"     # the "hacked" workstation of the infiltration act: quiet otherwise, so ground truth is exact


def cname(ip: str) -> str:
    """Container name of a range host (e.g. wr-h10, wr-ws21, wr-attacker, wr-bot101)."""
    last = int(ip.rsplit(".", 1)[1])
    if ip == ATTACKER:
        return "wr-attacker"
    if ip in BOTS:
        return f"wr-bot{last}"
    if ip in WORKSTATIONS or ip == COMPROMISED:
        return f"wr-ws{last}"
    return f"wr-h{last}"


SERVICE_PORTS = "21 23 25 110 143 443 445 3306 3389 8080"


def server_script(ip: str, chunk_seconds: int) -> str:
    """Services a server offers + its own rotating capture (one sensor per machine)."""
    if ip == WEB:
        svc = "python3 /opt/wr/webapp.py 80 &"
    elif ip == SSH:
        svc = "/usr/sbin/sshd; mkdir -p /www && echo '<h1>ops</h1>' > /www/index.html && httpd -p 80 -h /www;"
    else:
        svc = "mkdir -p /www && echo '<h1>files</h1>' > /www/index.html && httpd -p 80 -h /www;"
    return (f"{svc} for p in {SERVICE_PORTS}; do (nc -lk -p $p -e cat >/dev/null 2>&1 &); done; "
            f"exec tcpdump -i eth0 -n -U -Z root -G {chunk_seconds} -w /cap/c_%s.pcap 2>/dev/null")


def workstation_script() -> str:
    """Ordinary office traffic all day: web pages, intranet searches and logins, remote-shell-like and mail
    sessions (the same mix as demo/cyber_range.py, plus the intranet app)."""
    targets = " ".join(SERVERS)
    return (f"set -- {targets}; while true; do i=$((RANDOM % 5 + 1)); eval t=\\${{$i}}; "
            "wget -q -T 2 -O /dev/null http://$t/ 2>/dev/null; "
            f"if [ $((RANDOM % 3)) -eq 0 ]; then wget -q -T 2 -O /dev/null 'http://{WEB}/search?q=report' 2>/dev/null; fi; "
            f"if [ $((RANDOM % 8)) -eq 0 ]; then wget -q -T 2 -O /dev/null --post-data 'user=alice&password=correct-horse' http://{WEB}/login 2>/dev/null; fi; "
            "if [ $((RANDOM % 4)) -eq 0 ]; then (echo SSH-2.0-OpenSSH_9.6; sleep 1; echo ls -la; sleep 2; "
            "echo exit; sleep 1) | nc -w 6 $t 22 >/dev/null 2>&1 & fi; "
            "if [ $((RANDOM % 6)) -eq 0 ]; then (echo HELO ws.local; sleep 0.5; echo MAIL FROM:a@ws.local; "
            "sleep 0.5; echo RCPT TO:b@srv.local; sleep 0.5; echo DATA; echo report; echo .; "
            "sleep 0.5; echo QUIT) | nc -w 4 $t 25 >/dev/null 2>&1 & fi; "
            # a person clicks every 1-3 s; the 0.1-0.3 s pace of demo/cyber_range.py looked like a flood to the
            # lab-trained model (War Room, 2026-11-27: 915 of 1,177 normal-traffic alarms were port-80 'DoS')
            "sleep $((RANDOM % 3 + 1)); done")


@dataclass(frozen=True)
class Attack:
    id: str
    name: str
    category: str              # the IDS class it corresponds to in CIC-IDS2017
    mitre: str                 # MITRE ATT&CK technique
    mitre_name: str
    description: str
    seconds: int               # rough duration
    sources: tuple[str, ...]   # attacker addresses (ground truth for the stopwatch)
    targets: tuple[str, ...]
    commands: tuple = field(default=())   # filled by build(): ((container, shell command), ...)

    def public(self) -> dict:
        return {"id": self.id, "name": self.name, "category": self.category, "mitre": self.mitre,
                "mitre_name": self.mitre_name, "description": self.description, "seconds": self.seconds,
                "sources": list(self.sources), "targets": list(self.targets)}


def _t(*ips: str) -> tuple[str, ...]:
    return tuple(check_target(ip) for ip in ips)


CATALOG: dict[str, Attack] = {a.id: a for a in [
    Attack("portscan", "Port scan (nmap SYN, fast)", "PortScan", "T1046", "Network Service Discovery",
           "nmap -sS -T4 over ports 1-1000 of every server", 25, (ATTACKER,), tuple(SERVERS)),
    Attack("stealth_scan", "Slow stealth scan (nmap -T1)", "PortScan", "T1046", "Network Service Discovery",
           "nmap -sS -T1 (one probe every 15 s) on 3 ports of 2 servers - built to slip under thresholds",
           100, (ATTACKER,), (WEB, SSH)),
    # Real-world reconnaissance the training data never contained (CIC-IDS2017's PortScan is TCP SYN/connect only):
    # do the detector and the learning loop cope with new scan styles? Recon only, same nmap, same guard.
    Attack("udp_scan", "UDP service scan (nmap -sU)", "PortScan", "T1046", "Network Service Discovery",
           "nmap -sU on the 20 most common UDP ports (DNS, SNMP, NTP...) of every server - a scan style absent "
           "from the training data", 60, (ATTACKER,), tuple(SERVERS)),
    Attack("host_sweep", "Host discovery sweep (nmap -sn)", "PortScan", "T1018", "Remote System Discovery",
           "ping-and-probe sweep of every machine in the office (ICMP echo/timestamp, TCP 80/443), the first "
           "step of most intrusions; no ports are scanned", 20, (ATTACKER,), tuple(SERVERS + WORKSTATIONS)),
    Attack("version_scan", "Service fingerprinting (nmap -sV)", "PortScan", "T1046",
           "Network Service Discovery (version detection)",
           "nmap -sV opens full connections and talks to each service to identify its software and version, "
           "as attackers do before choosing an exploit", 60, (ATTACKER,), (WEB, SSH)),
    Attack("ssh_bruteforce", "SSH brute force (hydra)", "BruteForce", "T1110", "Brute Force",
           "hydra tries a 181-word password list for user admin on the SSH server (8 at a time)", 120, (ATTACKER,), (SSH,)),
    Attack("slowloris", "Slow HTTP DoS (slowloris)", "DoS", "T1499", "Endpoint Denial of Service",
           "holds 200 half-open HTTP requests to the intranet web server for 60 s", 60, (ATTACKER,), (WEB,)),
    Attack("http_flood", "HTTP flood (Hulk-style)", "DoS", "T1499", "Endpoint Denial of Service",
           "30 threads hammer the intranet web server with uncacheable GET requests for 30 s (like CIC-IDS2017's "
           "DoS Hulk)", 35, (ATTACKER,), (WEB,)),
    Attack("ddos", "SYN flood from 3 bots (hping3)", "DDoS", "T1498", "Network Denial of Service",
           "three bot containers SYN-flood the web server at a moderate rate for about 20 s", 25, tuple(BOTS), (WEB,)),
    Attack("webattack", "Web attacks (SQLi, XSS, login guessing)", "WebAttack", "T1190",
           "Exploit Public-Facing Application",
           "SQL-injection and XSS probes and password guessing against the intranet app for 45 s", 45,
           (ATTACKER,), (WEB,)),
    Attack("infiltration", "Lateral movement from a hacked workstation", "Infiltration", "T1046",
           "Network Service Discovery (internal)",
           "simulated: workstation .29 is treated as already compromised and scans the inside network "
           "(no malware is run)", 30, (COMPROMISED,), tuple(SERVERS)),
]}


def build(attack_id: str) -> list[tuple[str, str]]:
    """The (container, command) pairs of one attack. Every address is re-checked by the guard here."""
    a = CATALOG.get(attack_id)
    if a is None:
        raise KeyError(f"unknown attack {attack_id!r}; choose one of {sorted(CATALOG)}")
    srcs, tgts = _t(*a.sources), _t(*a.targets)
    T = " ".join(tgts)
    if a.id == "portscan":
        cmds = [(cname(srcs[0]), f"nmap -sS -T4 -p 1-1000 -n {T}")]
    elif a.id == "stealth_scan":
        cmds = [(cname(srcs[0]), f"nmap -sS -T1 -p 22,80,443 -n --max-retries 0 {T}")]
    elif a.id == "udp_scan":
        cmds = [(cname(srcs[0]), f"nmap -sU -T4 --top-ports 20 --max-retries 1 --host-timeout 45s -n {T}")]
    elif a.id == "host_sweep":
        # --send-ip: real IP probes; on one L2 segment nmap would otherwise use ARP, which no flow meter sees
        cmds = [(cname(srcs[0]), f"nmap -sn --send-ip -n {T}")]
    elif a.id == "version_scan":
        cmds = [(cname(srcs[0]), f"nmap -sV -T4 --top-ports 20 --version-light -n {T}")]
    elif a.id == "ssh_bruteforce":
        # -t 8 parallel logins, each its own SSH connection; the 181-word list ends with the right password
        cmds = [(cname(srcs[0]), f"hydra -l admin -P /opt/wr/passwords.txt -t 8 -I -V ssh://{tgts[0]}")]
    elif a.id == "slowloris":
        cmds = [(cname(srcs[0]), f"python3 -u /opt/wr/slowloris.py {tgts[0]} 80 200 60")]
    elif a.id == "http_flood":
        cmds = [(cname(srcs[0]), f"python3 -u /opt/wr/httpflood.py {tgts[0]} 30 30")]
    elif a.id == "ddos":
        cmds = [(cname(s), f"timeout 20 hping3 -S -p 80 -i u4000 {tgts[0]} 2>&1 | tail -n 3") for s in srcs]
    elif a.id == "webattack":
        cmds = [(cname(srcs[0]), f"python3 -u /opt/wr/webattack.py http://{tgts[0]} 45")]
    elif a.id == "infiltration":
        cmds = [(cname(srcs[0]), f"nmap -sT -T3 -p 1-300 -n {T}")]
    else:                     # a catalogue entry without a template is refused, never guessed
        raise KeyError(f"attack {attack_id!r} has no command template")
    return [(check_container(c), cmd) for c, cmd in cmds]
