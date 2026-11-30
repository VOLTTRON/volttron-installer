def tcp_vip_label(instance: dict) -> str:
    """Describe saved configuration without claiming a listener is active."""
    if address := instance.get("external_address"):
        return f"{address} (recorded config; not verified)"
    if address := instance.get("vip"):
        return f"{address} (legacy record; not verified)"
    return "TCP VIP not configured"
