# War Room range image: every machine of the Red-vs-Blue demo range runs from it (servers, workstations,
# attackers). Built ONCE while online (`python scripts/demo_check.py --build` or POST /range/build); the demo
# itself runs offline. Nothing here can reach outside the range: the Docker network it runs on is --internal.
FROM alpine:3.20
# hping3 is only packaged in Alpine's edge/testing repository (DDoS act); everything else is from 3.20.
RUN apk add --no-cache --repository=https://dl-cdn.alpinelinux.org/alpine/edge/testing hping3 \
 && apk add --no-cache nmap nmap-scripts tcpdump busybox-extras hydra openssh-server iptables python3 curl
# A deliberately weak test account for the SSH brute-force act (range only, never exposed: --internal network).
RUN adduser -D -s /bin/sh admin && echo 'admin:dragon' | chpasswd \
 && ssh-keygen -A \
 && sed -i 's/^#\?PasswordAuthentication.*/PasswordAuthentication yes/; s/^#\?PermitRootLogin.*/PermitRootLogin no/' /etc/ssh/sshd_config
COPY webapp.py slowloris.py webattack.py httpflood.py passwords.txt /opt/wr/
