from core.adapters import hardware_profile as hp


def test_memory_bandwidth_from_bus_width_and_clock():
    assert hp.vram_bandwidth_gbs(bus_width_bits=128, max_clock_mhz=14001) == 448.0  # RTX 5060 Ti, GDDR7
    assert hp.vram_bandwidth_gbs(bus_width_bits=384, max_clock_mhz=10501) == 1008.1  # RTX 4090, GDDR6X
    assert hp.vram_bandwidth_gbs(0, 14001) is None


def test_ram_bandwidth_counts_at_most_two_channels():
    assert hp.ram_bandwidth_gbs([6000, 6000]) == 96.0
    assert hp.ram_bandwidth_gbs([3200]) == 25.6
    assert hp.ram_bandwidth_gbs([3200] * 4) == 51.2
    assert hp.ram_bandwidth_gbs([]) is None
    assert hp.ram_bandwidth_gbs([0, 0]) is None


def test_missing_sensors_become_unknown_values(monkeypatch):
    def broken():
        raise OSError("no driver")

    monkeypatch.setattr(hp, "_read_gpu", broken)
    monkeypatch.setattr(hp, "_read_ram_speeds", broken)

    profile = hp.HardwareProbe().read()

    assert profile.gpu_name is None
    assert profile.vram_total_gb is None
    assert profile.ram_bandwidth_gbs is None
    assert profile.ram_total_gb > 0


def test_ram_speed_is_read_once(monkeypatch):
    calls = []
    monkeypatch.setattr(hp, "_read_gpu", lambda: None)
    monkeypatch.setattr(hp, "_read_ram_speeds", lambda: calls.append(1) or [6000, 6000])
    probe = hp.HardwareProbe()

    probe.read()
    assert probe.read().ram_bandwidth_gbs == 96.0
    assert len(calls) == 1
