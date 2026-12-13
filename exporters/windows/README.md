# Windows exporter

Install the official MSI (v0.31 or newer) with the collectors `cpu,logical_disk,memory,net,os,service,system`.
The old `cs` collector was removed; the memory collector now reports physical memory.

Restrict TCP 9182 to the monitoring server (replace the address):

```powershell
New-NetFirewallRule -DisplayName 'Prometheus Windows Exporter' -Direction Inbound -Protocol TCP -LocalPort 9182 -RemoteAddress 10.10.10.5 -Action Allow
```
