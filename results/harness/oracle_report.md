# Evaluation report: `rtl-oracle`

- Suite: `rtl` (20 tasks, 1 trials each)
- Agent: `fpga-oracle` (`fpga_mcp.evals_adapter:oracle`)
- Model: none reported
- Seed: 0; harness 0.1.0; git n/a
- Trials: 20 of 20 completed, 20 passed, 0 failed (0 with an agent, environment or grader error)

## Metrics

Rates: 95% Wilson score interval. Other metrics: 95% percentile bootstrap, 2,000 seeded resamples.

| Metric | Value [95% interval] | n |
| --- | --- | --- |
| Success rate | 100.0% [83.9, 100.0] | 20 |
| Cost per success (USD) | $0.0000 [0.0000, 0.0000] | 20 |
| Steps per task | 6.70 [6.50, 6.90] | 20 |
| Tool-call error rate | 0.0% [0.0, 2.8] | 134 |
| Latency p50 / p90 / p99 (ms) | 2394.9 / 2865.7 / 3809.9 | 20 |
| area_met (extra) | 1.000 [1.000, 1.000] | 4 |
| flip_flops (extra) | 12.000 [6.665, 18.200] | 15 |
| fmax_mhz (extra) | 381.425 [291.879, 475.611] | 13 |
| luts (extra) | 15.867 [9.400, 22.867] | 15 |
| simulate_calls (extra) | 1.000 [1.000, 1.000] | 20 |
| simulation_passed (extra) | 1.000 [1.000, 1.000] | 20 |
| timing_met (extra) | 1.000 [1.000, 1.000] | 13 |
| tool_calls (extra) | 6.700 [6.500, 6.900] | 20 |

Tokens: 0 input, 0 output, 0 cache read, 0 cache write. Total cost: $0.0000.

## Success rate by category

| Category | Success rate [95% interval] | n |
| --- | --- | --- |
| debug | 100.0% [67.6, 100.0] | 8 |
| optimise | 100.0% [51.0, 100.0] | 4 |
| write | 100.0% [67.6, 100.0] | 8 |

## Failure taxonomy

No failed trials.

## Stop reasons

| Stop reason | Trials |
| --- | --- |
| completed | 20 |

## Tasks

| Task | Category | Passed | Mean score | Mean steps | Mean latency (ms) | Failure labels |
| --- | --- | --- | --- | --- | --- | --- |
| d01_counter_enable | debug | 1/1 | 1.00 | 7.0 | 2616.8 |  |
| d02_fifo_full | debug | 1/1 | 1.00 | 7.0 | 2780.3 |  |
| d03_uart_bit_order | debug | 1/1 | 1.00 | 7.0 | 2455.2 |  |
| d04_mux_select | debug | 1/1 | 1.00 | 6.0 | 2153.7 |  |
| d05_pipeline_delay | debug | 1/1 | 1.00 | 7.0 | 2338.4 |  |
| d06_saturating_add | debug | 1/1 | 1.00 | 6.0 | 2049.1 |  |
| d07_traffic_fsm | debug | 1/1 | 1.00 | 7.0 | 2403.1 |  |
| d08_signed_max | debug | 1/1 | 1.00 | 6.0 | 2059.1 |  |
| o01_tick_divider | optimise | 1/1 | 1.00 | 7.0 | 2334.2 |  |
| o02_shared_adder | optimise | 1/1 | 1.00 | 6.0 | 2131.1 |  |
| o03_modulo_tick | optimise | 1/1 | 1.00 | 7.0 | 2584.4 |  |
| o04_serial_multiplier | optimise | 1/1 | 1.00 | 7.0 | 2581.7 |  |
| w01_gray_counter | write | 1/1 | 1.00 | 7.0 | 2397.3 |  |
| w02_edge_detector | write | 1/1 | 1.00 | 7.0 | 2392.5 |  |
| w03_priority_encoder | write | 1/1 | 1.00 | 6.0 | 3634.2 |  |
| w04_shift_register | write | 1/1 | 1.00 | 7.0 | 3851.2 |  |
| w05_pwm | write | 1/1 | 1.00 | 7.0 | 2506.1 |  |
| w06_debouncer | write | 1/1 | 1.00 | 7.0 | 2333.5 |  |
| w07_popcount | write | 1/1 | 1.00 | 6.0 | 2185.8 |  |
| w08_sequence_detector | write | 1/1 | 1.00 | 7.0 | 1868.3 |  |
