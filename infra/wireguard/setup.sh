#!/usr/bin/env bash
# WireGuard VPN setup for Polymarket proxy routing
#
# This script sets up a WireGuard tunnel between your Trading Hub server
# and a remote VPS. Only Polymarket API traffic is routed through the tunnel.
#
# Prerequisites:
#   - WireGuard installed on both server and VPS
#   - VPS in a non-restricted jurisdiction (e.g., Singapore, Netherlands)
#   - Root/sudo access on both machines
#
# Usage:
#   1. Edit the variables below
#   2. Run on your server: sudo bash setup.sh server
#   3. Run on your VPS:    sudo bash setup.sh vps

set -euo pipefail

# === CONFIGURATION - EDIT THESE ===
VPS_PUBLIC_IP="YOUR_VPS_IP"
VPS_WG_IP="10.0.0.1"
SERVER_WG_IP="10.0.0.2"
VPS_LISTEN_PORT="51820"

# Polymarket API endpoints to route through WireGuard
# Update these if Polymarket changes their infrastructure
POLYMARKET_DOMAINS=(
    "clob.polymarket.com"
    "gamma-api.polymarket.com"
    "data-api.polymarket.com"
)

# === FUNCTIONS ===

generate_keys() {
    local name=$1
    wg genkey | tee "${name}_private.key" | wg pubkey > "${name}_public.key"
    chmod 600 "${name}_private.key"
    echo "Generated keys for ${name}"
    echo "  Private: $(cat ${name}_private.key)"
    echo "  Public:  $(cat ${name}_public.key)"
}

setup_vps() {
    echo "=== Setting up WireGuard on VPS ==="

    if [ ! -f vps_private.key ]; then
        generate_keys "vps"
    fi

    VPS_PRIVATE=$(cat vps_private.key)

    cat > /etc/wireguard/wg0.conf << EOF
[Interface]
PrivateKey = ${VPS_PRIVATE}
Address = ${VPS_WG_IP}/24
ListenPort = ${VPS_LISTEN_PORT}
PostUp = iptables -A FORWARD -i wg0 -j ACCEPT; iptables -t nat -A POSTROUTING -o eth0 -j MASQUERADE
PostDown = iptables -D FORWARD -i wg0 -j ACCEPT; iptables -t nat -D POSTROUTING -o eth0 -j MASQUERADE

# Server peer - add the server's public key here after running setup on server
# [Peer]
# PublicKey = SERVER_PUBLIC_KEY
# AllowedIPs = ${SERVER_WG_IP}/32
EOF

    # Enable IP forwarding
    sysctl -w net.ipv4.ip_forward=1
    echo "net.ipv4.ip_forward=1" >> /etc/sysctl.conf

    # Start WireGuard
    systemctl enable wg-quick@wg0
    systemctl start wg-quick@wg0

    echo "VPS WireGuard setup complete."
    echo "Add the server's public key to /etc/wireguard/wg0.conf [Peer] section."
}

setup_server() {
    echo "=== Setting up WireGuard on Trading Hub Server ==="

    if [ ! -f server_private.key ]; then
        generate_keys "server"
    fi

    SERVER_PRIVATE=$(cat server_private.key)

    # Get VPS public key
    if [ ! -f vps_public.key ]; then
        echo "Error: vps_public.key not found. Run setup on VPS first and copy the public key."
        exit 1
    fi
    VPS_PUBLIC=$(cat vps_public.key)

    cat > /etc/wireguard/wg0.conf << EOF
[Interface]
PrivateKey = ${SERVER_PRIVATE}
Address = ${SERVER_WG_IP}/24
# No PostUp/PostDown needed - we use policy routing instead

[Peer]
PublicKey = ${VPS_PUBLIC}
Endpoint = ${VPS_PUBLIC_IP}:${VPS_LISTEN_PORT}
AllowedIPs = 0.0.0.0/0
PersistentKeepalive = 25
EOF

    # Start WireGuard
    systemctl enable wg-quick@wg0
    systemctl start wg-quick@wg0

    # Set up policy routing for Polymarket IPs only
    echo "Setting up split tunneling for Polymarket domains..."

    for domain in "${POLYMARKET_DOMAINS[@]}"; do
        # Resolve domain to IP(s)
        ips=$(dig +short "$domain" A 2>/dev/null || echo "")
        for ip in $ips; do
            if [[ $ip =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
                ip route add "$ip/32" via "$VPS_WG_IP" dev wg0 2>/dev/null || true
                echo "  Routed $domain ($ip) through WireGuard"
            fi
        done
    done

    echo ""
    echo "Server WireGuard setup complete."
    echo "Verify with: curl --interface wg0 https://ipinfo.io/json"
}

# === MAIN ===

case "${1:-}" in
    vps)
        setup_vps
        ;;
    server)
        setup_server
        ;;
    keys)
        generate_keys "${2:-node}"
        ;;
    *)
        echo "Usage: $0 {vps|server|keys [name]}"
        echo ""
        echo "  vps     - Set up WireGuard on the VPS"
        echo "  server  - Set up WireGuard on the Trading Hub server"
        echo "  keys    - Generate a key pair"
        exit 1
        ;;
esac
