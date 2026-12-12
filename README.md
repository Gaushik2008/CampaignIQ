# CampaignIQ

Evidence-grounded campaign decision engine for the **HackerRank Orchestrate December 2026** challenge.

**Current state:** Phase 3 checkpoint. The repository contains a read-only evidence retrieval engine, verified outcome/secondary-metric aggregation, and conservative budget optimization. It is **not** yet a complete 500-case submission or an NVIDIA-powered agent.

## Setup

Requires Python 3.11+ (no external dependencies for Phase 3).

Download the [official challenge starter dataset](https://github.com/interviewstreet/hackerrank-orchestrate-december26) and place the **unmodified** `dataset/` directory at the root of this checkout. The dataset is intentionally excluded from this repository.

```text
CampaignIQ/
  code/
    evidence.py
    metrics.py
    optimizer.py
    test_evidence.py
    test_optimizer.py
  dataset/              # local only, gitignored
```

Run tests:

```bash
python -m unittest discover -s code -p 'test_*.py' -v
```

Use the engine:

```python
import sys
sys.path.insert(0, "code")
from evidence import EvidenceStore
from metrics import aggregate
from optimizer import allocate

store = EvidenceStore("dataset")
request = store.requests(sample=True)[0]
evidence = store.retrieve(request)
print(aggregate(evidence))
print(allocate(evidence))
```

## Design

- `EvidenceStore`: loads the challenge SQLite files read-only and indexes reports by delivery; filters by each request's `as_of` cutoff.
- `aggregate`: selects latest visible report snapshots and computes confirmed qualifying outcomes and secondary constraint checks.
- `allocate`: funds eligible, confirmed ad/scope pairs within scope and ad limits; leaves unsupported budget unused.
- Tests cover all **500 scored** and **37 sample** requests for retrieval and constraint invariants. No final prediction claims are made.

## Roadmap

- [x] Dataset audit
- [x] Evidence retrieval
- [x] Foundational metric calculations
- [x] Budget allocation
- [ ] Creative/media interpretation
- [ ] NVIDIA NIM LLM/VLM agent
- [ ] End-to-end evaluator and traces
- [ ] Full sample benchmark
- [ ] All 500 scored outputs
- [ ] Submission packaging

## Security

Never commit `dataset/`, API keys, `.env` files, tokens, generated submissions, or model traces containing credentials.
