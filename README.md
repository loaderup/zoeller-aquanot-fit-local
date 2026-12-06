# Zoeller AquaNot Fit Local

A read-only community integration for the Zoeller AquaNot Fit 508 backup sump pump. It polls the controller over your local network every 10 seconds without sending pump commands. Polling works without a Z Control account or internet access. The confirmed device firmware version is **1.44**.

<!-- ha-marketplace:exclude-start -->
## Installation

[![Open Zoeller AquaNot Fit Local in Home Assistant Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=loaderup&repository=zoeller-aquanot-fit-local&category=integration)

Once the integration is listed in the catalog, search for **Zoeller AquaNot Fit Local** in **Settings → Marketplace** and install it. Until then, use the badge or select **Add from link** and paste this repository's GitHub URL.

For a manual install, copy the `custom_components/aquanot_fit` directory into Home Assistant's `custom_components` directory, then restart Home Assistant.
<!-- ha-marketplace:exclude-end -->

## Setup

Requires Home Assistant **2026.11.0** or later.

1. In **Settings → Devices & services → Add integration**, select **Zoeller AquaNot Fit Local** and enter the controller's private IPv4 address. You can find it in your router's device list.
2. Open the integration's device page to see the readings. Use **Reconfigure** if the controller moves to a different address.

## Hardware compatibility

| AquaNot Fit 508 system | Zoeller SKU | LAN verification |
| --- | --- | --- |
| Standalone backup system | 508-0014 | Verified on firmware 1.44 |
| ProPak with M53 primary pump | 508-0015 | Pending |
| ProPak with M63 primary pump | 508-0020 | Pending |
| ProPak with M98 primary pump | 508-0016 | Pending |

Zoeller lists the same Fit controller, part 155368, for the standalone backup system and all three ProPak packages. [Zoeller model comparison](https://zoellerpumps.com/wp-content/uploads/sites/3/2025/01/FM3525-Sales-Sheet-Aquanot-508.pdf#page=2) · [Standalone service parts](https://zoellerpumps.com/wp-content/uploads/sites/3/2026/03/Installation-Instructions-Aquanot-508-Fit-FM3120-155744-G.pdf#page=3) · [ProPak service parts](https://zoellerpumps.com/wp-content/uploads/sites/3/2025/08/FM3148-155891-D.pdf#page=6)

## Entities

| Group | Home Assistant entities |
| --- | --- |
| Measurements | Battery voltage, Charge current, Pump motor current, Pump runtime, System runtime |
| Pump and float activity | Observed backup runtime (24h), Observed backup runtime (7d), Last observed backup runtime increase, Operational float activations, High water float activations |
| Live states and alarms | Pump running, Battery charging, High water alarm, AC power missing, Low battery, Bad battery, Pump fault, Float fault, Active alarm |
| Connection diagnostics | Connection status, Connectivity, Last poll failure, Last failed poll time, Observed brief dropouts (24h), Poll success rate (24h) |
| Optional diagnostics, disabled by default | Latched alarm, Operational float open, High water float open |
| Numeric sources for automations and statistics, hidden by default | Battery voltage, Charge current, Pump motor current, Total pump runtime, Total system runtime |

Pump activity, motor current, and pump runtime describe the 12 V DC backup pump. The separately powered primary AC pump's current and runtime require a separate measurement. [ProPak installation manual](https://zoellerpumps.com/wp-content/uploads/sites/3/2025/08/FM3148-155891-D.pdf#page=3)

The controller's system runtime is displayed in 365-day years, days, and remaining whole minutes. The underlying numeric counter is still available in Home Assistant's entity list for statistics and automations.

The device page saves the last verified battery voltage, currents, and runtimes locally in Home Assistant. When the controller stops responding, including at startup, the most recently saved readings remain visible and are marked as last known. The display starts receiving values once the controller has provided a valid reading.

**Connection status** stays **Live** for the first minute after a valid reading, then shows **Stale** until two minutes have elapsed. **Connectivity** stays on during this period and turns off when the controller is **Offline**. **Last poll failure** shows the most recent read error from the current Home Assistant session.

Live measurements and alarm entities retain their last verified state for two minutes after the last valid reading. They become unavailable once those two minutes have elapsed and recover with the next valid reading. Live alarms need a new reading after a Home Assistant restart. For a high-water automation, alert when the alarm entity turns `on`, clear it on a fresh `off` reading, and handle `unavailable` as a separate monitoring fault. Keep the controller's built-in alarm enabled.

## Activity and health history

The backup pump activity sensors show observed runtime over the last 24 hours and 7 days, along with how much of each window Home Assistant observed. History starts with the first verified reading after this feature is installed. A runtime increase counts toward a window when the corresponding measurement interval fits inside it. **Last observed backup runtime increase** shows when Home Assistant saw the controller's lifetime runtime counter increase. The counter measures motor runtime, which can include the controller's routine self-tests.

The brief-dropout count groups consecutive failed polls into one interruption when communication recovers before the controller is considered offline. **Last failed poll time** records when Home Assistant last failed to get a valid reading. Activity history is stored locally and survives a Home Assistant restart.

**Poll success rate (24h)** is the percentage of completed polls in the last 24 hours that returned verified data. A poll that succeeds after a retry counts as one success. The entity attributes show the success and failure counts and the earliest poll included. This history starts with the first completed poll after the sensor is installed.

## Download diagnostics

As an administrator, go to **Settings → Devices & services → Zoeller AquaNot Fit Local**. Open the integration’s settings or select the **Configure** gear, then choose **Download diagnostics**. The JSON file contains anonymous controller summaries with firmware versions, connection states, failure categories, and aggregate poll counts. Its filename is always `aquanot-fit-diagnostics.json`. The report excludes network addresses, identifiers, names, credentials, timestamps, raw telemetry, and Home Assistant system metadata.

The integration polls over local HTTP and uses the controller's device identifier to keep the same entities after an address change. Use this feed on a trusted local network. Test fixtures contain invented identifiers and readings.

[Zoeller AquaNot resources](https://zoellerpumps.com/aquanot-resources/)

## Contributing

Contributions are welcome. Open an [issue](https://github.com/loaderup/zoeller-aquanot-fit-local/issues) or [pull request](https://github.com/loaderup/zoeller-aquanot-fit-local/pulls) on GitHub. For bug reports, include the controller model, firmware version, Home Assistant version, and a diagnostics report from AquaNot Diagnostics when available.

## Disclaimer

Zoeller AquaNot Fit Local is an independent community integration for Zoeller hardware. Use it at your own risk.

## License

Released under the [MIT License](LICENSE).
