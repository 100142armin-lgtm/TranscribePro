"""Virtual playback endpoints (VB-CABLE, SteelSeries Sonar Aux) get full-duplex treatment."""
import pytest

from core.audio_capture import AudioPlayback
from core.receive_playback import is_virtual_cable_output_name


@pytest.mark.parametrize("name", [
    "CABLE Input (VB-Audio Virtual Cable)",
    "CABLE In 16ch (VB-Audio Virtual Cable)",
    "SteelSeries Sonar - Aux (SteelSeries Sonar Virtual Audio Device)",
    "steelseries sonar - aux",
])
def test_isolated_virtual_outputs_recognized(name):
    assert is_virtual_cable_output_name(name, False)
    assert AudioPlayback._is_cable_playback(name)


@pytest.mark.parametrize("name", [
    "Speakers (Realtek(R) Audio)",
    "SteelSeries Sonar - Gaming (SteelSeries Sonar Virtual Audio Device)",
    "SteelSeries Sonar - Chat (SteelSeries Sonar Virtual Audio Device)",
    "CABLE Output (VB-Audio Virtual Cable)",
])
def test_other_outputs_not_treated_as_isolated(name):
    assert not is_virtual_cable_output_name(name, False)
    assert not AudioPlayback._is_cable_playback(name)


def test_virtual_output_does_not_block_microphone():
    playback = AudioPlayback("vb-cable")
    playback.uses_virtual_cable = True
    playback._echo_until = float("inf")
    assert playback.blocks_microphone() is False