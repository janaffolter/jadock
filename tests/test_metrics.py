from napdock.metrics import IoCounters, counter_delta, cpu_percent, extract_counters, io_rates


def stats(total, pre_total, system, pre_system, online=4):
    return {
        "cpu_stats": {"cpu_usage": {"total_usage": total}, "system_cpu_usage": system, "online_cpus": online},
        "precpu_stats": {"cpu_usage": {"total_usage": pre_total}, "system_cpu_usage": pre_system},
    }


def test_cpu_percent_one_full_core_on_four_cores_is_100():
    # container used 1s of CPU while the 4-core system offered 4s -> one core's worth
    assert cpu_percent(stats(2_000_000_000, 1_000_000_000, 14_000_000_000, 10_000_000_000)) == 100.0


def test_cpu_percent_small_value():
    value = cpu_percent(stats(1_021_000_000, 1_000_000_000, 14_000_000_000, 10_000_000_000))
    assert abs(value - 2.1) < 1e-9


def test_cpu_percent_zero_usage():
    assert cpu_percent(stats(5, 5, 200, 100)) == 0.0


def test_cpu_percent_falls_back_to_percpu_length():
    s = stats(200, 100, 2000, 1000, online=None)
    s["cpu_stats"]["cpu_usage"]["percpu_usage"] = [1, 2]
    assert cpu_percent(s) == 100 / 1000 * 2 * 100


def test_cpu_percent_unusable_inputs_return_none():
    assert cpu_percent({}) is None
    assert cpu_percent({"cpu_stats": {}, "precpu_stats": {}}) is None
    assert cpu_percent(stats(10, 5, 100, 0)) is None  # zeroed precpu: no previous sample
    assert cpu_percent(stats(10, 5, 100, 100)) is None  # system counter did not advance
    assert cpu_percent(stats(5, 10, 200, 100)) is None  # counter went backwards (restart)


def test_extract_counters_sums_interfaces_and_blkio_ops_case_insensitively():
    payload = {
        "networks": {"eth0": {"rx_bytes": 10, "tx_bytes": 5}, "eth1": {"rx_bytes": 1, "tx_bytes": 2}},
        "blkio_stats": {"io_service_bytes_recursive": [
            {"op": "read", "value": 100}, {"op": "Write", "value": 50}, {"op": "Total", "value": 150},
        ]},
    }
    assert extract_counters(payload) == IoCounters(rx=11, tx=7, blk_read=100, blk_write=50)


def test_extract_counters_handles_missing_sections():
    assert extract_counters({"networks": None, "blkio_stats": {"io_service_bytes_recursive": None}}) == IoCounters()


def test_counter_delta_and_reset():
    assert counter_delta(100, 150) == 50
    assert counter_delta(None, 150) is None
    assert counter_delta(150, 10) is None  # reset after container restart


def test_io_rates():
    prev = IoCounters(rx=0, tx=0, blk_read=0, blk_write=0)
    cur = IoCounters(rx=1000, tx=1000, blk_read=400, blk_write=100)
    rates = io_rates(prev, cur, 10.0)
    assert (rates.net_bps, rates.blk_bps) == (200.0, 50.0)


def test_io_rates_none_on_reset_or_missing_interval():
    cur = IoCounters(rx=5, tx=5)
    assert io_rates(IoCounters(rx=100, tx=0), cur, 10.0) is None
    assert io_rates(None, cur, 10.0) is None
    assert io_rates(IoCounters(), cur, 0.0) is None
