# Nyx Radar input contract v1

For the Kotlin Bluetooth bridge (stage 2) and any other sensor. Radar does not
change when a new sensor arrives: the sensor only has to speak this format.

## Sending
One JSON object per line, to `nyx radar ingest FILE` (or on stdin).
From an Android app, call Termux's RUN_COMMAND with that command.
Lines are sealed into the vault at once; nothing is kept in the clear, and no
fingerprint is needed to add findings (only to read them).

## Fields
| field  | type   | required | meaning |
|--------|--------|----------|---------|
| src    | string | yes | "wifi", "ble" or "bt" |
| id     | string | yes | hardware address, aa:bb:cc:dd:ee:ff |
| t      | int    | no  | time seen, ms since 1970 (default: now) |
| name   | string | no  | network or device name |
| rssi   | int    | no  | signal strength, dBm |
| lat, lon, acc | number | no | where it was seen; acc in metres |
| vendor | string | no  | maker name, if known |
| raw    | string | no  | BLE advertisement bytes, base64 (stage 2 uses it to follow a device across address changes) |

## Example
    {"src":"ble","id":"c0:ff:ee:00:00:09","t":1765400000000,"name":"Tag","rssi":-70,"lat":34.09,"lon":-118.36,"acc":15}

Bad lines are skipped and counted; the command exits 1 if any were bad.
