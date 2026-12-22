import sys
from pathlib import Path
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import pytest

from csi_rig import protocol
from csi_rig.decode import decode_file
from csi_rig.protocol import T_STATUS, encode_record
from csi_rig.rawlog import RawWriter
from tests.csi_logcheck import bytes_that_are_not_records


def _decoded_log(tmp_path, data):
    stem = tmp_path / "log"
    with RawWriter(stem) as w:
        w.write(data, 1, 1.0)
    return decode_file(stem), stem


_REC = encode_record(T_STATUS, b"\x00" * 44)
_LOG = encode_record(protocol.T_LOG, b"\x03ok")


@pytest.mark.parametrize("cut", [1, 2, 3, 5, 20, len(_REC) - 1])
def test_a_record_cut_at_the_end_is_not_stray_bytes(tmp_path, cut):
    d, stem = _decoded_log(tmp_path, _REC + _LOG + _REC[:cut])
    assert d.damage.tolist() == [[len(_REC + _LOG), cut]]      # the decoder does call it damage
    assert bytes_that_are_not_records(d, stem) == []


@pytest.mark.parametrize("name, data", [
    ("text at the end", _REC + _LOG + b"wifi: sta started\n"),
    ("text between records", _REC + b"phy init\n" + _REC),
    ("cut-looking run in the middle", _REC + _REC[:5] + _LOG),
    ("cut-looking run, then text", _REC + _REC[:1] + b"abc"),
    ("one byte that is not C5", _REC + b"\x00"),
    ("two bytes C5 then not 1D", _REC + b"\xC5\x00"),
    ("sync then unknown type", _REC + protocol.SYNC + b"\x7f"),
    ("sync then wrong version", _REC + protocol.SYNC + b"\x02\x09"),
    ("text, then a cut record", _REC + b"abc" + _REC[:1]),
])
def test_other_bytes_are_still_stray(tmp_path, name, data):
    d, stem = _decoded_log(tmp_path, data)
    assert len(d.damage) > 0
    assert bytes_that_are_not_records(d, stem), name
