import pynetbox

NB_URL = "http://10.140.15.59"
TOKEN = "nbt_xpa76oXq8qtS.53PLQX0daAU1NDRbvI2GVxUyWEggBBfiuZzhYaIZ"


nb = pynetbox.api(
    "https://10.140.15.59",
    token="nbt_xpa76oXq8qtS.53PLQX0daAU1NDRbvI2GVxUyWEggBBfiuZzhYaIZ"
)

nb.http_session.verify = False


devices = nb.dcim.devices.filter(name__ic="USACRSSRFSW")

for dev in devices:
    name = dev.name

    # Get last octet from hostname
    last_octet = str(int(name[-3:]))

    ip_str = f"10.140.1.{last_octet}/24"

    print(f"Processing {name} -> {ip_str}")

    # Get the IP (already exists)
    ip = nb.ipam.ip_addresses.get(address=ip_str)

    if not ip:
        print(f"Skipping {name}: IP not found")
        continue

    # Get the interface
    intf = nb.dcim.interfaces.get(device_id=dev.id, name="Vlan1400")

    if not intf:
        print(f"Skipping {name}: Vlan1400 not found")
        continue

    # Assign IP to interface
    ip.assigned_object_type = "dcim.interface"
    ip.assigned_object_id = intf.id
    ip.save()

    # Set as primary IP
    dev.primary_ip4 = ip.id
    dev.save()