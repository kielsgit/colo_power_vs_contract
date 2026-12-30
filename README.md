# colo_power_vs_contract

Answers a question every colocation customer should be able to answer: **which cages are close to their contracted power limit, and when will they reach it?** It compares each cage's actual draw with its contractual kVA, forecasts when it will cross 80%, 90% and 100%, and gives each one a status and a recommended action.

> **Prototype on sample data.** The data has the shape of the Equinix SmartView power API, but the tool has not been run against a live account. Cage names and figures below are invented. Independent project, not affiliated with Equinix.

## Example

From the included sample data:

| Status | Cage | Draw | Limit | Now | 7-day peak | Headroom | Trend | Days to 80 / 90 / 100% |
|---|---|---|---|---|---|---|---|---|
| CRITICAL | SV1:01:000101 | 111.6 kVA | 120 kVA | 93% | 96% | 4.8 kVA | +0.5%/mo | 0 / 0 / 422 |
| WARNING | NY4:02:000202 | 168.0 kVA | 200 kVA | 84% | 86% | 28.0 kVA | +1.75%/mo | 0 / 102 / 273 |
| AT_RISK | DC2:01:000303 | 52.8 kVA | 80 kVA | 66% | 70% | 24.0 kVA | +2.4%/mo | 176 / 301 / 426 |
| NO_CONTRACT_DATA | LD5:01:000606 | 38.2 kVA | not returned | | | | | |

DC2 is the useful one: at 66% it looks fine today, but its growth reaches the warning level in about six months, which is roughly when a power increase would have to be ordered.

## How it works

| Step | Tool | |
|---|---|---|
| 1. Find the cages | `tools/discover_cages.py` | From the SmartView power hierarchy |
| 2. Collect | `tools/fetch_current_power.py`, `fetch_trending_power.py` | Draw, contract limit, 7-day peak and daily history |
| 3. Evaluate | `tools/evaluate_power.py` | Status, headroom, forecast and flags |
| 4. Advise | An AI agent, following [the workflow](workflows/power_draw_vs_contract.md) | Recommendations per cage, from a fixed playbook |
| 5. Publish | `tools/publish_to_sheets.py` | A Google Sheet with a summary, detail, recommendations and history |

**Code does the math, AI writes the advice.** Every number comes from `evaluate_power.py` and can be reproduced. The agent is told to use only those numbers.

- Status uses the worse of the current draw and the 7-day peak, because peaks are what trip breakers.
- The forecast is a straight line through the daily history. A noisy trend is flagged as low confidence.
- It also flags uneven primary and redundant feeds, spiky load and active breaker alarms.
- A cage with no contract limit is reported as such, never guessed.

## Run it on sample data

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python tools/make_sample_data.py     # no account needed
python tools/evaluate_power.py       # prints each cage's status
cat .tmp/advisor_brief.md
pytest                               # 8 tests on the rules
```

For a live account, copy `.env.example` to `.env`, add Equinix API credentials, and follow [workflows/power_draw_vs_contract.md](workflows/power_draw_vs_contract.md). It also lists what to verify on the first live run.

Built AI-assisted by [Kiel Anderson](https://kielanderson.com).
