---
name: Peripheral works / doesn't work
about: Tell us how a device behaved with an app (especially ones marked "untested on hardware")
labels: hardware-report
---

**Device:** exact model, USB VID:PID (`lsusb`) or I2C address (`i2cdetect -y 1`).
**App and OS:** e.g. `sensors` on doodad / stock M5 / Gh0st, and `git -C ~/apps log -1 --oneline`.
**What happened:** works / partly / not detected / wrong values. Paste the app's output or
`cp0-app log <app>`.
