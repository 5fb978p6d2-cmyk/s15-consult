# S15 Consult

A diagnostics dashboard for the Nissan S15 200SX / Silvia (SR20DET), in the spirit of Nissan DataScan.
It talks to the engine ECU over the 14-pin Consult I port and shows live data in your browser.

**Read only.** It reads data and never sends commands that change how the engine runs
(no active tests, no fault code clearing).

## What you need

- A Consult 14-pin to USB cable with an FTDI chip (for example OBD2 Australia's CANISC14PUSB).
- A Windows laptop.

## Install

Download `S15-Consult-Setup.exe` from the latest [release](../../releases/latest) and run it.
Windows warns about an unknown publisher the first time: click **More info → Run anyway**.
It installs to `C:\s15-consult` with Desktop and Start-menu shortcuts, and needs no administrator rights.

## Use

1. Plug the cable into the car and the laptop, and turn the ignition on (or start the engine).
2. Open **S15 Consult**, pick the Consult cable in the port list and press **Connect**.

The dashboard shows RPM, road speed, coolant, battery, throttle, airflow meter, injector pulse,
ignition timing, idle air valve, O2 sensor, fuel trims and purge valve, plus switch and relay lights.
Values the ECU doesn't report are listed at the bottom.

Every session is logged under `C:\s15-consult\logs`: events, metrics and a CSV of readings,
kept for 12 weeks. **S15 Register Scan** (Start menu) finds every value your ECU reports.

## Development

```
pip install -r requirements.txt pytest
python -m pytest tests          # runs against a fake ECU (Linux/macOS)
python dashboard.py --demo      # dashboard with simulated data
```

Pushing a tag such as `v1.0.0` (matching `__version__` in `consult_stream.py`) makes GitHub Actions
build and smoke-test the Windows apps, build the installer and publish it on a release.
