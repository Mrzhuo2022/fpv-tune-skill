"""diff/dump parsing and release-aware parameter semantics."""

from fpv_tune.core.diff_parser import firmware_name, parse_diff


def test_parses_45_header_and_settings(diff_45):
    result = parse_diff(diff_45)
    assert result.firmware.version == "4.5.1"
    assert result.settings["roll_p_gain"] == "45"
    assert result.settings["dterm_lpf1_dyn_max_hz"] == "150"
    assert result.lines_parsed > 40


def test_legacy_44_names_mapped_to_canonical(diff_44):
    result = parse_diff(diff_44)
    assert result.firmware.version == "4.4.2"
    # old axis-first names -> canonical axis_gain names
    assert result.settings["roll_p_gain"] == "42"
    assert result.settings["pitch_d_gain"] == "40"
    assert result.settings["yaw_f_gain"] == "120"
    # legacy filter name mapped
    assert result.settings["gyro_lpf1_dyn_max_hz"] == "500"
    assert result.renamed_from["roll_p_gain"] == "p_roll"


def test_modern_d_max_names_mapped():
    text = "# Betaflight / STM32F405 2026.6.2\nset d_roll = 30\nset d_max_roll = 40\nset d_max_gain = 37\n"
    result = parse_diff(text)
    assert result.settings["d_min_roll"] == "30"
    assert result.settings["roll_d_gain"] == "40"
    assert result.settings["d_min_gain"] == "37"
    assert result.firmware.version == "2026.6.2"


def test_style_inference_without_header():
    result = parse_diff("set p_roll = 45\n")
    assert result.firmware.version_source == "assumed"
    assert result.firmware.raw_header == ""
    assert result.settings["roll_p_gain"] == "45"


def test_firmware_name_rendering_per_version():
    assert firmware_name("d_min_roll", "4.5.1") == "d_min_roll"
    assert firmware_name("roll_d_gain", "4.5.1") == "d_roll"
    assert firmware_name("d_min_roll", "2025.12.5") == "d_roll"
    assert firmware_name("roll_d_gain", "2025.12.5") == "d_max_roll"
    assert firmware_name("roll_p_gain", "4.4.2") == "p_roll"
    assert firmware_name("d_min_gain", "4.5.1") == "d_max_gain"


def test_multiple_pid_profiles_never_flattened():
    text = "profile 0\nset d_roll = 30\nprofile 1\nset d_roll = 75\nprofile 0\n"
    result = parse_diff(text)
    assert result.multiple_profiles
    assert result.settings == {}


def test_trailing_comments_stripped():
    result = parse_diff("set tpa_rate = 65 # note here\n")
    assert result.settings["tpa_rate"] == "65"
