"""Owner authentication boundary for a future trusted-loopback proxy.

Never enable on an untrusted listener. Caddy must overwrite the client-IP header,
not pass one supplied by the browser. Owner user ID must be administrator configured.
"""

import settings
import ipaddress, json, subprocess


class AccessDenied(Exception):
    pass


def owner_verified(remote_ip, owner_id, resolver=subprocess.run):
    try:
        ip = ipaddress.ip_address(remote_ip)
        permitted = (
            ipaddress.ip_network("100.64.0.0/10")
            if ip.version == 4
            else ipaddress.ip_network("fd7a:115c:a1e0::/48")
        )
        if ip not in permitted:
            raise AccessDenied()
        result = resolver(
            ["/usr/bin/tailscale", "whois", "--json", str(ip)],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        d = json.loads(result.stdout)
        node = d["Node"]
        user = d["UserProfile"]
        ips = [str(ipaddress.ip_interface(x).ip) for x in node.get("Addresses", [])]
        if str(ip) not in ips or node.get("Tags") or int(user["ID"]) != int(owner_id):
            raise AccessDenied()
        return True
    except (KeyError, ValueError, TypeError, OSError, subprocess.SubprocessError):
        raise AccessDenied() from None


def allow_mutation(origin, content_type, requested_with):
    if (
        origin != settings.ORIGIN
        or content_type.split(";", 1)[0].strip().lower() != "application/json"
        or requested_with != "1"
    ):
        raise AccessDenied()
    return True
