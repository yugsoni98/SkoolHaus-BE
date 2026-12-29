# Punch machines (ZKTeco, eSSL and similar)

SkoolHaus takes punches from machines in push mode, also called ADMS or cloud mode.

1. Register the machine under **Attendance > Devices** with its serial number (printed
   on the back, or under Menu > System Info). If the school has a fixed public IP
   address, enter it too, so only calls from the school are heard.
2. Map each user id on the machine to a staff member or pupil (`PUT /attendance/device-users`).
3. On the machine, set Comm > Cloud Server: the server's address and port 443, HTTPS on,
   proxy off.

Machines call `/iclock/cdata` and `/iclock/getrequest` at the root of the server. The web
server forwards those paths to the API:

```nginx
location /iclock/ {
    proxy_pass http://skoolhaus_api/api/v1/attendance/iclock/;
    proxy_set_header X-Forwarded-For $remote_addr;
}
```

Not yet checked against a real machine: the handshake options and the punch line layout
follow the published push protocol and common open-source servers. Test with one machine
before rolling out.
