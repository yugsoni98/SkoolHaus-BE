// k6 load test for the morning rush: parents opening the app home at once.
// Run against a staging server, never production:
//   k6 run -e BASE=https://staging.example.in -e TOKENS=tokens.txt loadtest/home.js
// tokens.txt holds one parent access token per line.
import http from "k6/http";
import { check } from "k6";
import { SharedArray } from "k6/data";

const tokens = new SharedArray("tokens", () => open(__ENV.TOKENS).split("\n").filter(Boolean));

export const options = {
  scenarios: {
    rush: { executor: "ramping-vus", startVUs: 0, stages: [
      { duration: "30s", target: 50 }, { duration: "2m", target: 50 }, { duration: "15s", target: 0 },
    ] },
  },
  thresholds: { http_req_duration: ["p(95)<500"], http_req_failed: ["rate<0.01"] },
};

export default function () {
  const token = tokens[__VU % tokens.length];
  const res = http.get(`${__ENV.BASE}/api/v1/me/home`, {
    headers: { Authorization: `Bearer ${token}`, "Accept-Encoding": "gzip" },
  });
  check(res, { "status is 200": (r) => r.status === 200 });
}
