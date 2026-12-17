# Evaluation report: `rtl-noop`

- Suite: `rtl` (20 tasks, 1 trials each)
- Agent: `noop` (`noop`)
- Model: none reported
- Seed: 0; harness 0.1.0; git n/a
- Trials: 20 of 20 completed, 0 passed, 20 failed (0 with an agent, environment or grader error)

## Metrics

Rates: 95% Wilson score interval. Other metrics: 95% percentile bootstrap, 2,000 seeded resamples.

| Metric | Value [95% interval] | n |
| --- | --- | --- |
| Success rate | 0.0% [0.0, 16.1] | 20 |
| Cost per success (USD) | n/a (no successes) | 0 |
| Steps per task | 0.00 [0.00, 0.00] | 20 |
| Tool-call error rate | 0.0% [0.0, 0.0] | 0 |
| Latency p50 / p90 / p99 (ms) | 0.0 / 0.0 / 0.0 | 20 |
| area_met (extra) | 0.000 [0.000, 0.000] | 4 |
| flip_flops (extra) | 16.250 [4.250, 28.000] | 4 |
| fmax_mhz (extra) | 192.020 [157.080, 226.960] | 2 |
| luts (extra) | 74.000 [47.000, 119.250] | 4 |
| simulate_calls (extra) | 0.000 [0.000, 0.000] | 20 |
| simulation_passed (extra) | 0.200 [0.050, 0.400] | 20 |
| timing_met (extra) | 1.000 [1.000, 1.000] | 2 |
| tool_calls (extra) | 0.000 [0.000, 0.000] | 20 |

Tokens: 0 input, 0 output, 0 cache read, 0 cache write. Total cost: $0.0000.

## Success rate by category

| Category | Success rate [95% interval] | n |
| --- | --- | --- |
| debug | 0.0% [0.0, 32.4] | 8 |
| optimise | 0.0% [0.0, 49.0] | 4 |
| write | 0.0% [0.0, 32.4] | 8 |

## Failure taxonomy

Heuristic label for each of the 20 failed trials.

| Label | Trials | Share | |
| --- | --- | --- | --- |
| premature_stop | 20 | 100.0% | `##############################` |

- `premature_stop`: the agent stopped before doing meaningful work

## Stop reasons

| Stop reason | Trials |
| --- | --- |
| completed | 20 |

## Tasks

| Task | Category | Passed | Mean score | Mean steps | Mean latency (ms) | Failure labels |
| --- | --- | --- | --- | --- | --- | --- |
| d01_counter_enable | debug | 0/1 | 0.00 | 0.0 | 0.0 | premature_stop |
| d02_fifo_full | debug | 0/1 | 0.00 | 0.0 | 0.0 | premature_stop |
| d03_uart_bit_order | debug | 0/1 | 0.00 | 0.0 | 0.0 | premature_stop |
| d04_mux_select | debug | 0/1 | 0.00 | 0.0 | 0.0 | premature_stop |
| d05_pipeline_delay | debug | 0/1 | 0.00 | 0.0 | 0.0 | premature_stop |
| d06_saturating_add | debug | 0/1 | 0.00 | 0.0 | 0.0 | premature_stop |
| d07_traffic_fsm | debug | 0/1 | 0.00 | 0.0 | 0.0 | premature_stop |
| d08_signed_max | debug | 0/1 | 0.00 | 0.0 | 0.0 | premature_stop |
| o01_tick_divider | optimise | 0/1 | 0.50 | 0.0 | 0.0 | premature_stop |
| o02_shared_adder | optimise | 0/1 | 0.50 | 0.0 | 0.0 | premature_stop |
| o03_modulo_tick | optimise | 0/1 | 0.50 | 0.0 | 0.0 | premature_stop |
| o04_serial_multiplier | optimise | 0/1 | 0.50 | 0.0 | 0.0 | premature_stop |
| w01_gray_counter | write | 0/1 | 0.00 | 0.0 | 0.0 | premature_stop |
| w02_edge_detector | write | 0/1 | 0.00 | 0.0 | 0.0 | premature_stop |
| w03_priority_encoder | write | 0/1 | 0.00 | 0.0 | 0.0 | premature_stop |
| w04_shift_register | write | 0/1 | 0.00 | 0.0 | 0.0 | premature_stop |
| w05_pwm | write | 0/1 | 0.00 | 0.0 | 0.0 | premature_stop |
| w06_debouncer | write | 0/1 | 0.00 | 0.0 | 0.0 | premature_stop |
| w07_popcount | write | 0/1 | 0.00 | 0.0 | 0.0 | premature_stop |
| w08_sequence_detector | write | 0/1 | 0.00 | 0.0 | 0.0 | premature_stop |
