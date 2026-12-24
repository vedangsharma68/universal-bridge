# Universal Device Bridge

Universal Device Bridge is an open-source tool for moving files from a browser to a computer over the same local network. A computer running the Python bridge receives files. Send from an iPhone in Safari using the receiver's QR code, or open a nearby receiver from another computer running the bridge. The recipient approves the connection and each file. There are no accounts, cloud relays or telemetry.

**Use unencrypted HTTP only for initial testing with sample files on a trusted private network. It is unsuitable for production.** Anyone able to observe the traffic could read files and pairing credentials. Keep the port off the public internet.

## What you can do

- Discover other computers running the bridge on your Wi-Fi.
- Pair a phone browser by scanning a QR code or opening an invitation link.
- Offer several files at once, follow transfer progress, and download the verified files on the receiver.

## Run on Windows

Install [Python 3.10 or later](https://www.python.org/downloads/windows/) and [Git](https://git-scm.com/downloads/win). Use these commands in PowerShell to start the host.

```powershell
git clone https://github.com/vedangsharma68/universal-bridge.git
cd universal-bridge
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m udb
```

If Windows asks about firewall access, allow Python on private networks. Open [http://127.0.0.1:8765](http://127.0.0.1:8765) on the PC for the receiver dashboard.

### Start the host on macOS or Linux

With Git and Python 3.10 or later installed, run these commands in a terminal. Then open the same receiver dashboard at `http://127.0.0.1:8765`.

```sh
git clone https://github.com/vedangsharma68/universal-bridge.git
cd universal-bridge
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/python -m udb
```

## Send your first files

Connect both devices to the same trusted Wi-Fi and keep the receiver process running.

- **From an iPhone** — Scan the receiver dashboard's QR code with the Camera app and open the link in Safari. You can also copy the invitation link from the dashboard and open it on the iPhone. Browser pages can't browse the LAN's mDNS device list.
- **From another computer** — Start the bridge there too. Open its local dashboard, find the receiving computer under **Nearby receivers**, click **Connect**, then choose **Request pairing** in the sender tab.

1. Compare the code in the sender tab with the code on the receiver. Click **Approve** on the receiver only if they match.
2. On the sender, choose **Select files**, pick one or more files, then choose **Request transfer**. On the receiver, approve or decline each file. Keep the sender tab open while accepted files upload.
3. When a file shows **Verified** on the receiver, click **Download**. Save everything you need before stopping the host with `Ctrl+C`.

## Troubleshooting

- On Windows, run `ipconfig` in PowerShell and find the **IPv4 Address** under the PC's Wi-Fi adapter. Confirm the dashboard link shows that address. A VPN, multiple network adapters or an unresolved route can cause automatic detection to use the wrong address.
- Restart the host with an explicit address such as `.\.venv\Scripts\python.exe -m udb --host-ip 192.168.1.42`, substituting your PC's Wi-Fi address. Open the desktop dashboard again and scan its current QR code.
- Check that the network allows devices to communicate with each other. Guest Wi-Fi and access points with client isolation often prevent this. A VPN or the Windows firewall can also block the connection. If necessary, allow inbound TCP traffic on the chosen port for the private network profile.
- If TCP port `8765` is in use, start with `--port 8766` and open `http://127.0.0.1:8766` on the PC. The QR code includes the selected port.
- If pairing expires or the link has already been used, go back to the desktop dashboard and scan the current QR code.
- If a nearby computer is missing, check that the bridge is running on both computers and the Wi-Fi allows multicast DNS on UDP `5353`. A computer removed from Wi-Fi can remain listed briefly while its discovery records expire. On a Wi-Fi or address change, restart the bridge on the affected computer. Use its QR or invitation link if discovery is unavailable.
- Run `python -m udb --help` from the virtual environment for host options. Start with `--no-discovery` to turn off device discovery and nearby requests while keeping QR pairing.

## How it works

The receiver dashboard provides discovery, invitations, approvals, and verified downloads. The sender page provides a file picker and progress. FastAPI serves both pages and handles transfers. Desktop controls and downloads are accessible only from the receiver computer's loopback address.

```mermaid
flowchart LR
    PC["Windows browser"] -->|"Loopback · QR, approvals, downloads"| API["FastAPI<br/>udb/app.py"]
    iPhone["iPhone Safari"] -->|"Wi-Fi · pair, offer, upload"| API
    CLI["Host CLI<br/>udb/__main__.py"] --> API
    CLI --> Network["LAN IPv4 detection and QR encoding<br/>udb/network.py"]
    API --> Discovery["Nearby receiver discovery<br/>udb/discovery.py"]
    Discovery <-->|"Local mDNS"| Peers["Other bridge hosts"]
    API --> Network
    API --> Pair["Invitations and sender sessions<br/>udb/pairing.py"]
    API --> Transfer["Offers and file verification<br/>udb/transfers.py"]
    API --> UI["Desktop and sender pages<br/>udb/static/"]
    Transfer --> Disk["Temporary local storage"]
```

1. Each bridge host advertises its name, address, and port over local multicast DNS. Discovery records contain no pairing credentials, and device names are unverified. A nearby pairing request expires after 90 seconds if left pending. Approval starts a 30-minute sender session. A QR invitation is a separate, single-use link that expires after five minutes. Both pairing paths require receiver approval before the sender can offer files.
2. Safari sends filenames and sizes before sending file bytes. The desktop approves each file individually. After approval, the sender reads the file in chunks to calculate its SHA-256 digest, then uploads the original file with the digest.
3. FastAPI streams bytes to temporary storage using server-generated names, so upload names cannot control destination paths or overwrite another transfer. The host checks the exact byte count and SHA-256 digest before offering a download and discards failed uploads. HTTP carries both the file and the digest in cleartext, which lets an attacker on the network modify both.

The sender also opens a WebSocket for pairing and file status. If Wi-Fi drops, it reconnects and receives a fresh state snapshot. File uploads and downloads continue over streaming HTTP. The sender needs a new invitation if its session expires or the host restarts.

## Limits and storage

- Select up to 20 files per offer, with a combined size of at most 1 GiB. A single file can be up to 1 GiB.
- Each host run tracks up to 100 file offers and reserves up to 4 GiB for offers, uploads and verified files. You need enough free space in your system's temporary folder.
- Staged and verified files, pairing state and file offers belong to the current host process. The temporary directory is cleaned up when the host exits normally. Save verified downloads to a permanent location before closing the host.
- Transfers run from the sender browser to the PC over IPv4. Keep Safari open until uploads complete.
- Automatic discovery finds running bridge hosts on the local IPv4 network. A phone using only Safari can pair with a receiver but does not appear in the discovery list.

## Test

Use these commands in PowerShell from the repository root to install the test dependencies and run the suite.

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[test]"
.\.venv\Scripts\python.exe -m pytest
```

On macOS or Linux, use `.venv/bin/python` in place of `.\.venv\Scripts\python.exe`.

To test discovery on two computers, start the bridge on both and check each dashboard for the other receiver. Connect, approve pairing, and transfer a small file. Quit one bridge and verify it disappears from the other dashboard. Restart it and confirm it reappears. To test a lost connection, disconnect one computer from Wi-Fi and allow time for its discovery records to expire.

For a Windows and iPhone smoke test, pair the devices and offer two small sample files. Approve one and decline the other. Verify that the approved file is downloadable and that the declined file never uploads. Use PowerShell to calculate the download's digest.

```powershell
Get-FileHash -Algorithm SHA256 "$env:USERPROFILE\Downloads\sample.txt"
```

Expand the verified file's details on the desktop and compare its SHA-256 digest with the PowerShell result case-insensitively. Restart the host and check for an empty transfer list and a fresh QR invitation.

## License

Released under the [MIT License](LICENSE). The bundled browser SHA-256 library has its own [MIT copyright notice](udb/static/js-sha256-LICENSE.txt).
