import scrapli
from scrapli.driver.core import IOSXEDriver
from rich import print as rprint
import pprint
import json
from Inventory import (CRSSRF, CRNSRF, GSTSRF, GSTMUG, GSTRUG, TRITUG, GSTELN,
                       CORSRF, CORGRU, CORCHU, TRISRF, ELKWHS, TWCPIN, TWCJUN,
                       TWCVIS, TWCVUG, HEMSRF, HEMHUG,CRNEXO, CRNPBJ,CRNLEE, CRNRTK,
                       GSTBDV)

#Load creds from json file
with open("login.json","r") as file:
    login = json.load(file)

# find your color in hex, then set it to a variable to use in coloring your output
dark_green = "#005f00"

# Dictionary to store groups and their devices
# Commment out the groups you don't want to use.
groups = {
#           "CRSSRF": CRSSRF,
#           "CRNSRF": CRNSRF,
#           "GSTSRF": GSTSRF,
#           "GSTMUG": GSTMUG,
#           "GSTRUG": GSTRUG,
#           "TRITUG": TRITUG,
#           "GSTELN": GSTELN,
#           "CORSRF": CORSRF,
#           "CORGRU": CORGRU,
#           "CORCHU": CORCHU,
#           "TRISRF": TRISRF,
#           "ELKWHS": ELKWHS,
#           "TWCPIN": TWCPIN,
#           "TWCJUN": TWCJUN,
#           "TWCVIS": TWCVIS,
#           "TWCVUG": TWCVUG,
#           "HEMSRF": HEMSRF,
#           "HEMHUG": HEMHUG,
#          "CRNEXO": CRNEXO,
#           "CRNPBJ": CRNPBJ,
#           "CRNLEE": CRNLEE,
#           "CRNRTK": CRNRTK,
           "GSTBDV": GSTBDV,
        
}
for group_name, devices in groups.items():
    for device in devices:
        hostname = device["hostname"]
        try:
            with IOSXEDriver(       
                host=device["host"],
                auth_username = login["auth_username"],
                auth_password = login["auth_password"],
                auth_secondary= login["auth_secondary"],
                auth_strict_key = login["auth_strict"],
                port = login["port"],
                ssh_config_file = login["ssh_config"]
            ) as conn:

                rprint(f"[green]Connected to {device['host']}[/green]")
                
       
# Send the command to get the interface status
                response = conn.send_command("show interfaces")
        
# Parse the output (using Genie in this case)
                parsed_output = response.genie_parse_output()
        
# Debugging: Check the parsed output structure
# depth=3 ensures nested dictionaries are shown but not fully expanded    
        #pprint.pprint(parsed_output, depth=3) 
        
        
                for interface, details in parsed_output.items():
            
# Filter out virtual interfaces based on interface name

                    if any(v in interface for v in ["Vlan","Loopback","Port-Channel"]):
                        rprint(f"[yellow]Skipping virtual interface: {interface}[/yellow]")
                        continue  # Skip virtual interfaces
            
                    last_input = details.get('last_input', 'N/A')
                    last_output = details.get('last_output', 'N/A')

                    rprint(f"[cyan]Inspecting interface: {interface}[/cyan]")
                    rprint(f"[green]Last Input: {last_input}, Last Output: {last_output}[/green]")


        

                    if last_input == "never" and last_output == "never":
                        rprint(f"[red]Shutting down interface {interface} (last input and output never)[/red]")

                        shutdown_response = conn.send_configs(configs=[f"interface {interface}",
                                                               "shutdown",
                                                               "no description"])
                        
                        rprint(f"[yellow]Shutdown command sent to interface {interface}[/yellow]")
                
                    else:
                        rprint(f"[green]Skipping interface {interface} (last input: {last_input}, last output: {last_output})[/green]")
                
        except scrapli.exceptions.ScrapliAuthenticationFailed as e:
            rprint(f"[red]Authentication failed for {device['host']}:[/red] {e}")
        except Exception as e:
            rprint(f"[yellow]Error connecting to {device['host']}: {e}[/yellow]") 

