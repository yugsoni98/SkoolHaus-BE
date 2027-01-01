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

Not yet checked against a real machine: the handshake options and the punch line layout
follow the published push protocol and common open-source servers. Test with one machine
before rolling out.
