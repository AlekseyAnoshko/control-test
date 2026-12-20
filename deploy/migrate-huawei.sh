#!/bin/bash
# Migration of the existing Astra USB installation. Run outside a test.
set -Eeuo pipefail
umask 077
OLD=wlx001d43501e71
AP=10.10.10.201
DNS=/etc/control-test-dnsmasq.conf
NFT=/etc/control-test/gateway.nft
BACKUP=/var/backups/control-test-huawei
F=control-test-firewall.service
T=control-test-firewall.timer
D=control-test-dnsmasq.service
W=control-test-wifi.service
MODE=${1:-check}
[[ $EUID == 0 ]] || { echo "Run with sudo"; exit 1; }
exec 9>/run/control-test-migrate.lock
flock -n 9
restore() {
    systemctl stop "$T" "$F" "$D"
    cp -a "$BACKUP/dnsmasq.conf" "$DNS"
    cp -a "$BACKUP/gateway.nft" "$NFT"
    nft -f "$BACKUP/restore.nft"
    systemctl start "$F"
    systemctl start "$T" "$D"
    if [[ -f "$BACKUP/monitor-enabled" ]]; then systemctl enable "$W"; fi
    if [[ -f "$BACKUP/monitor-active" ]]; then systemctl start "$W"; fi
}
case "$MODE" in
    rollback)
        [[ -f "$BACKUP/ready" ]]
        nft -c -f "$BACKUP/restore.nft"
        dnsmasq --test --conf-file="$BACKUP/dnsmasq.conf"
        nmcli connection modify Control-Test-LAN connection.autoconnect no
        nmcli connection down Control-Test-LAN || true
        restore
        mv "$BACKUP" "$BACKUP-$(date +%Y%m%d-%H%M%S)"
        exit 0 ;;
    check|apply) ;;
    *) echo "check | apply | rollback"; exit 1 ;;
esac
ip -4 addr show ens9 | grep -F '10.10.10.1/24 '
curl -ksS --noproxy '*' --interface ens9 --max-time 5 "https://$AP/" -o /dev/null
[[ $(sysctl -n net.ipv4.ip_forward) == 1 && ! -e /sys/class/net/$OLD ]]
grep -Fxq "interface=$OLD" "$DNS"
grep -Fxq 'dhcp-range=10.10.10.100,10.10.10.250,255.255.255.0,1h' "$DNS"
grep -q "$OLD" "$NFT"
grep -q vpn_proxy_ports "$NFT"
grep -q control-test-ai-warning "$NFT"
systemctl is-active --quiet "$T"
systemctl is-active --quiet "$D"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
sed -e "s/^interface=$OLD$/interface=ens9/" \
    -e 's/^dhcp-range=10\.10\.10\.100,10\.10\.10\.250,/dhcp-range=10.10.10.10,10.10.10.199,/' \
    -e '/^dhcp-lease-max=/d' "$DNS" > "$TMP/dnsmasq.conf"
printf '\ndhcp-lease-max=256\n' >> "$TMP/dnsmasq.conf"
sed "s/$OLD/ens9/g" "$NFT" > "$TMP/gateway.nft"
sed -i '/iifname "ens9" meta nfproto ipv6 counter drop/a\
        iifname "ens9" ip saddr 10.10.10.201 ct direction reply ct state established counter accept' "$TMP/gateway.nft"
grep -q 'ct direction reply' "$TMP/gateway.nft"
{ echo 'delete table inet control_test'; cat "$TMP/gateway.nft"; } > "$TMP/apply.nft"
dnsmasq --test --conf-file="$TMP/dnsmasq.conf"
nft -c -f "$TMP/apply.nft"
echo "Huawei: ens9 / DHCP 10.10.10.10–199"
[[ $MODE == apply ]] || exit 0
mkdir -m 700 "$BACKUP"
cp -a "$DNS" "$BACKUP/dnsmasq.conf"
cp -a "$NFT" "$BACKUP/gateway.nft"
if systemctl is-active --quiet "$W"; then touch "$BACKUP/monitor-active"; fi
if systemctl is-enabled --quiet "$W"; then touch "$BACKUP/monitor-enabled"; fi
{ echo 'delete table inet control_test'; nft list table inet control_test; } > "$BACKUP/restore.nft"
nft -c -f "$BACKUP/restore.nft"
touch "$BACKUP/ready"
trap 'trap - ERR; restore; exit 1' ERR
systemctl stop "$T" "$F" "$D"
systemctl disable --now "$W"
cat "$TMP/dnsmasq.conf" > "$DNS"
cat "$TMP/gateway.nft" > "$NFT"
nft -f "$TMP/apply.nft"
systemctl start "$F"
systemctl start "$T" "$D"
systemctl is-active --quiet "$D"
systemctl is-active --quiet "$T"
curl -ksS --noproxy '*' --interface ens9 --max-time 5 "https://$AP/" -o /dev/null
trap - ERR
echo "Migration complete. USB monitor disabled."
