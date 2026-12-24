# Universal Device Bridge

Universal Device Bridge v0.1 is an open-source tool for sending files from an iPhone browser to a Windows PC on the same local network. Run the Python desktop host, scan its QR code, then approve the phone and each file on the PC. The phone uses Safari and needs no app or account. Transfers stay on the local network and the bridge runs without cloud services or telemetry.

This early release uses unencrypted HTTP and WebSockets. Use it for initial testing on a trusted private network with sample files. Keep the port off the public internet and out of production. Anyone able to observe the traffic could read the files and pairing credentials.

## Run on Windows

Install [Python 3.10 or later](https://www.python.org/downloads/windows/) and [Git](https://git-scm.com/downloads/win). Use these commands in PowerShell to start the host.

```powershell
git clone https://github.com/vedangsharma68/universal-bridge.git
cd universal-bridge
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m udb
```

1. Connect the PC and iPhone to the same trusted Wi-Fi network. If Windows asks about firewall access, allow Python on private networks.
2. Open [http://127.0.0.1:8765](http://127.0.0.1:8765) in a browser on the PC. Keep PowerShell and the desktop dashboard open during transfers.
3. Scan the dashboard QR code with the iPhone Camera and open the link in Safari. You can also copy the Wi-Fi invitation link from the dashboard and open it on the iPhone. Both use the PC's Wi-Fi IPv4 address.
4. Compare the pairing code shown in Safari and on the PC, then approve the matching request on the PC. Safari receives the approval over its open WebSocket.
5. Select files on the iPhone and submit them for review. Accept or decline each file on the PC. Safari sends the accepted files while the page stays open.
6. Download the verified files from the desktop dashboard. Save any files you want to keep before stopping the host with `Ctrl+C`.

You can also run `udb` from an activated virtual environment. Run `python -m udb --help` to view the host options.

### Start the host on macOS or Linux

With Git and Python 3.10 or later installed, run these commands in a terminal. Then open the same loopback dashboard and follow the pairing and transfer steps above.

```sh
git clone https://github.com/vedangsharma68/universal-bridge.git
cd universal-bridge
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/python -m udb
```

### If Safari cannot connect

- On Windows, run `ipconfig` in PowerShell and find the **IPv4 Address** under the PC's Wi-Fi adapter. Confirm the dashboard link shows that address. A VPN, multiple network adapters or an unresolved route can cause automatic detection to use the wrong address.
- Restart the host with an explicit address such as `.\.venv\Scripts\python.exe -m udb --host-ip 192.168.1.42`, substituting your PC's Wi-Fi address. Open the desktop dashboard again and scan its current QR code.
- Check that the network allows devices to communicate with each other. Guest Wi-Fi and access points with client isolation often prevent this. A VPN or the Windows firewall can also block the connection. If necessary, allow inbound TCP traffic on the chosen port for the private network profile.
- If TCP port `8765` is in use, start with `--port 8766` and open `http://127.0.0.1:8766` on the PC. The QR code includes the selected port.
- If pairing expires or the link has already been used, go back to the desktop dashboard and scan the current QR code.

## How it works

The Windows dashboard provides the QR invitation, local approvals, upload status and verified downloads. The mobile layout gives the sender a file picker and transfer status. Both are static web pages served by the same Python FastAPI process running under Uvicorn. The desktop controls and downloads require a loopback connection.

```mermaid
flowchart LR
    PC["Windows browser"] -->|"Loopback · QR, approvals, downloads"| API["FastAPI<br/>udb/app.py"]
    iPhone["iPhone Safari"] -->|"HTTP · pair, offer, stream files"| API
    API -->|"WebSocket · pairing and file status"| iPhone
    CLI["Host CLI<br/>udb/__main__.py"] --> API
    CLI --> Network["LAN IPv4 detection and QR encoding<br/>udb/network.py"]
    API --> Network
    API --> Pair["Invitations and sender sessions<br/>udb/pairing.py"]
    API --> Updates["Sender updates<br/>udb/updates.py"]
    API --> Transfer["Offers and file verification<br/>udb/transfers.py"]
    API --> UI["Desktop and sender pages<br/>udb/static/"]
    Transfer --> Disk["Temporary local storage"]
```

1. The QR code carries a random, single-use invitation that expires after five minutes. Redeeming it starts a 30-minute sender session with a random bearer token. The session can offer files after desktop approval.
2. Safari sends filenames and sizes before sending file bytes. The desktop approves each file individually. After approval, the sender reads the file in chunks to calculate its SHA-256 digest, then uploads the original file with the digest.
3. FastAPI streams the body into temporary storage and checks the exact byte count and SHA-256 digest before offering the download. Failed uploads are discarded. The digest checks the integrity of the transferred bytes. File contents and the digest travel in cleartext over HTTP and can be modified together in transit.

After scanning the invitation, Safari opens a WebSocket for the pairing decision and keeps it open for file approvals and transfer results. It authenticates with the sender session token and receives only that session's state. If the connection drops, the page reconnects with increasing delays and receives a fresh snapshot, including decisions made while it was disconnected. Uploads and downloads continue to stream over HTTP. The sender still needs a new invitation if its session expired or the host restarted.

## Limits and storage

- Select up to 20 files per offer, with a combined size of at most 1 GiB. A single file can be up to 1 GiB.
- Each host run tracks up to 100 file offers and reserves up to 4 GiB for offers, uploads and verified files. You need enough free space in your system's temporary folder.
- Staged and verified files, pairing state and file offers belong to the current host process. The temporary directory is cleaned up when the host exits normally. Save verified downloads to a permanent location before closing the host.
- Transfers run from the sender browser to the PC over IPv4. Keep Safari open until uploads complete.

## Test

Use these commands in PowerShell from the repository root to install the test dependencies and run the suite.

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[test]"
.\.venv\Scripts\python.exe -m pytest
```

For a Windows and iPhone smoke test, pair the devices and offer two small sample files. Briefly turn off Wi-Fi on the iPhone, approve one file on the desktop, and restore Wi-Fi on the iPhone. Confirm that the sender reconnects and picks up the approval. Then decline the other file on the PC. Verify that the approved file is downloadable and that the declined file never uploads. Use PowerShell to calculate the download's digest.

```powershell
Get-FileHash -Algorithm SHA256 "$env:USERPROFILE\Downloads\sample.txt"
```

Expand the verified file's details on the desktop and compare its SHA-256 digest with the PowerShell result case-insensitively. Restart the host and check for an empty transfer list and a fresh QR invitation.

## License

Released under the [MIT License](LICENSE). The bundled browser SHA-256 library has its own [MIT copyright notice](udb/static/js-sha256-LICENSE.txt).
