## S15 Consult 1.0.0

First release, for the Nissan S15 200SX / Silvia SR20DET (tested against ECU 23710-93F00).

- Live dashboard: RPM gauge, 13 values with min/max and trends, and indicator lights for switches and relays.
- Connect button with automatic cable detection; reconnects by itself after a dropout or ignition cycle.
- Diagnostics log: every session's events, metrics and readings (CSV), plus register scans, kept for 12 weeks.
- Register scanner that finds every value the ECU reports.
- Read only: never sends commands that change the car.
- Local web server hardened against other websites (CSRF, DNS rebinding) and invalid requests.
- Windows installer with Desktop and Start-menu shortcuts; no Python needed.
