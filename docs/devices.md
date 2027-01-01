# Punch machines (ZKTeco, eSSL and similar)

SkoolHaus takes punches from machines in push mode, also called ADMS or cloud mode.

The serial number is printed on the machine, so it is never enough on its own. A
registered machine is heard only when it calls with its own key in the path, or from the
address the school pinned for it.

1. Register the machine under **Attendance > Devices** with its serial number (printed
   on the back, or under Menu > System Info). The screen then shows the machine's server
   path once, with its key in it: `https://<server>/iclock/k/<key>/`. Only a hash of the key
   is kept, so copy it then. **New Key** makes another and stops the old one at once.
2. If the machine's cloud server setting takes only an address and no path, it can't send a
   key. Pin the school's fixed public IP address on the machine instead. That needs the
   web server to pass the real caller address (`FORWARDED_ALLOW_IPS`, see the deployment
   notes).
3. Map each user id on the machine to a staff member or pupil (`PUT /attendance/device-users`).
4. On the machine, set Comm > Cloud Server: the server path (or address) and port 443,
   HTTPS on, proxy off.

Calls from a registered serial that bring neither the key nor the pinned address are
refused. Each machine on the screen shows how many were refused, when, and from which
address, and the first refusal in an hour goes into the school's audit log as
`attendance.device.refused`. Calls from serials nobody registered are logged as
`device_unknown`.

Machines call `/iclock/cdata` and `/iclock/getrequest` (or the same under
`/iclock/k/<key>/`) at the root of the server. The web server forwards those paths to the
API:

```nginx
location /iclock/ {
    proxy_pass http://skoolhaus_api/api/v1/attendance/iclock/;
    proxy_set_header X-Forwarded-For $remote_addr;
}
```

## Punches and the machine's clock

A batch is answered `OK: n`, n being the lines read. A batch past 512 KB, or with more than
2,000 new punches, is read only in part: the answer counts only what was read and the
machine's stamp isn't moved on, so it sends the rest again (lines already kept are skipped).

Punches dated more than `punch_future_minutes` (30 by default) ahead of the server's clock,
or dated before the machine was added, are kept but not counted, since the machine's clock
is wrong; the devices screen shows how many. Set the machine's date and time to fix it.

Taps within `punch_double_tap_minutes` (2 by default) are one punch. A day with one punch is
an in with no out, shown as missing out once the day is over. Late is worked out from
`staff_day_starts` and `staff_late_grace_minutes` (10 by default). When a user id on the
machine is matched to a person, the punches it sent earlier make that person's days.

Not yet checked against a real machine: the handshake options and the punch line layout
follow the published push protocol and common open-source servers. Test with one machine
before rolling out.
