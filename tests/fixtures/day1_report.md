# Day 1 report — mock dashboard data

The fixture contains 198 example log lines from four independent timelines.
The synthetic examples below illustrate the intended dashboard. All times are UTC on 7 December 2026.

| Signal | Service | First example | Evidence |
|---|---|---|---|
| Benign demand | auth-service | 09:18 | A1, 620 requests/s without errors |
| Memory trend | order-service | 09:23 | A2, 11 minutes before the example OOM |
| Connection pool exhaustion | postgres-db | 09:24 | A3, followed by A4 and A5 in incident I3 |
| Database timeout | order-service | 09:25 | A4 |
| HTTP 503 | api-gateway | 09:26 | A5 |
| Latency spike | payment-service | 09:20 | A6, 12 minutes before the example timeout |

These six examples feed mock predictions and recommendations. Precision and recall are unavailable without ground truth and a detector run.
