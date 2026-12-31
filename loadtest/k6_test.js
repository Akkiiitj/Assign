import http from "k6/http";
import { check, sleep } from "k6";
import { Counter, Trend } from "k6/metrics";

const TARGET = __ENV.TARGET_URL || "http://edge:8080";
const EMAIL = __ENV.TEST_EMAIL || "alice@demo.local";
const PASSWORD = __ENV.TEST_PASSWORD || "DemoPass123!";
const USER_PREFIX = __ENV.TEST_USER_PREFIX || "";
const USER_COUNT = Number.parseInt(__ENV.TEST_USER_COUNT || "1", 10);

const genQueued = new Counter("eduad_generate_202_queued");
const genNoCredits = new Counter("eduad_generate_402_credits");
const genRateLimited = new Counter("eduad_generate_429_ratelimit");
const genServerErr = new Counter("eduad_generate_5xx_error");
const genOtherErr = new Counter("eduad_generate_other_error");
const genDuration = new Trend("eduad_generate_duration_ms", true);

export const options = {
  scenarios: {
    concurrent_creators: {
      executor: "ramping-vus",
      startVUs: 0,
      stages: [
        { duration: "10s", target: 50 },
        { duration: "40s", target: 50 },
        { duration: "10s", target: 0 },
      ],
      gracefulRampDown: "5s",
    },
  },
  thresholds: {
    http_req_duration: ["p(95)<1500"],
    eduad_generate_5xx_error: ["count<5"],
  },
};

function emailFor(index) {
  if (USER_PREFIX) {
    return `${USER_PREFIX}${String(index).padStart(2, "0")}@demo.local`;
  }
  return EMAIL;
}

export function setup() {
  if (!Number.isInteger(USER_COUNT) || USER_COUNT < 1 || USER_COUNT > 50) {
    throw new Error("TEST_USER_COUNT must be an integer from 1 to 50");
  }
  if (USER_COUNT > 1 && !USER_PREFIX) {
    throw new Error("TEST_USER_PREFIX is required when TEST_USER_COUNT is greater than 1");
  }

  const tokens = [];
  for (let index = 1; index <= USER_COUNT; index++) {
    const res = http.post(
      `${TARGET}/api/auth/login`,
      JSON.stringify({ email: emailFor(index), password: PASSWORD }),
      { headers: { "Content-Type": "application/json" }, tags: { phase: "setup_login" } },
    );
    check(res, { "setup login 200": (response) => response.status === 200 });
    if (res.status !== 200) {
      throw new Error(`Login failed for ${emailFor(index)}: ${res.status}`);
    }
    tokens.push(res.json("access_token"));
    if (index < USER_COUNT) sleep(0.55); // Stay within the public auth limiter.
  }
  return { tokens };
}

export default function (data) {
  const token = data.tokens[(__VU - 1) % data.tokens.length];
  const idempotencyKey = `k6-${__VU}-${__ITER}-${Date.now()}`;
  const headers = {
    Authorization: `Bearer ${token}`,
    "Content-Type": "application/json",
    "Idempotency-Key": idempotencyKey,
  };
  const payload = JSON.stringify({
    product_name: `LoadTest Product VU${__VU}`,
    style_preset: "product-hero",
  });

  const generateResponse = http.post(`${TARGET}/api/generate`, payload, { headers });
  genDuration.add(generateResponse.timings.duration);

  if (generateResponse.status === 202) {
    genQueued.add(1);
    const jobId = generateResponse.json("job_id");
    for (let poll = 0; poll < 2; poll++) {
      sleep(1);
      const pollResponse = http.get(`${TARGET}/api/jobs/${jobId}`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      check(pollResponse, { "job poll returns 200 or 429": (response) => response.status === 200 || response.status === 429 });
    }
  } else if (generateResponse.status === 402) {
    genNoCredits.add(1);
  } else if (generateResponse.status === 429) {
    genRateLimited.add(1);
  } else if (generateResponse.status >= 500) {
    genServerErr.add(1);
  } else {
    genOtherErr.add(1);
  }

  sleep(0.5);
}
