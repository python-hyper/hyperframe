from hyperframe.frame import (
    Frame, Flags, DataFrame, PriorityFrame, RstStreamFrame, SettingsFrame,
    PushPromiseFrame, PingFrame, GoAwayFrame, WindowUpdateFrame, HeadersFrame,
    ContinuationFrame, AltSvcFrame, OriginFrame, PriorityUpdateFrame,
    ExtensionFrame
)
from hyperframe.exceptions import (
    UnknownFrameError, InvalidPaddingError, InvalidFrameError, InvalidDataError
)
import struct
import pytest


def decode_frame(frame_data):
    f, length = Frame.parse_frame_header(frame_data[:9])
    f.parse_body(memoryview(frame_data[9:9 + length]))
    assert 9 + length == len(frame_data)
    return f


class TestGeneralFrameBehaviour:
    def test_base_frame_ignores_flags(self):
        f = Frame(0)
        flags = f.parse_flags(0xFF)
        assert not flags
        assert isinstance(flags, Flags)

    def test_base_frame_cant_serialize(self):
        f = Frame(0)
        with pytest.raises(NotImplementedError):
            f.serialize()

    def test_base_frame_cant_parse_body(self):
        data = b''
        f = Frame(0)
        with pytest.raises(NotImplementedError):
            f.parse_body(data)

    def test_parse_frame_header_unknown_type_strict(self):
        with pytest.raises(UnknownFrameError) as excinfo:
            Frame.parse_frame_header(
                b'\x00\x00\x59\xFF\x00\x00\x00\x00\x01',
                strict=True
            )
        exception = excinfo.value
        assert exception.frame_type == 0xFF
        assert exception.length == 0x59
        assert str(exception) == (
            "UnknownFrameError: Unknown frame type 0xFF received, "
            "length 89 bytes"
        )

    def test_parse_frame_header_ignore_first_bit_of_stream_id(self):
        s = b'\x00\x00\x00\x06\x01\x80\x00\x00\x00'
        f, _ = Frame.parse_frame_header(s)

        assert f.stream_id == 0

    def test_parse_frame_header_unknown_type(self):
        frame, length = Frame.parse_frame_header(
            b'\x00\x00\x59\xFF\x00\x00\x00\x00\x01'
        )
        assert frame.type == 0xFF
        assert length == 0x59
        assert isinstance(frame, ExtensionFrame)
        assert frame.stream_id == 1

    def test_flags_are_persisted(self):
        frame, length = Frame.parse_frame_header(
            b'\x00\x00\x59\xFF\x09\x00\x00\x00\x01'
        )
        assert frame.type == 0xFF
        assert length == 0x59
        assert frame.flag_byte == 0x09

    def test_raw_flag_byte_is_preserved(self):
        frame, length = Frame.parse_frame_header(
            b'\x00\x00\x00\x08\x09\x00\x00\x00\x00'
        )
        assert isinstance(frame, WindowUpdateFrame)
        assert length == 0
        assert frame.flags == set()
        assert frame.flag_byte == 0x09

    def test_reparsing_frame_clears_previous_flags_and_padding(self):
        frame = DataFrame(1)
        frame.parse_flags(0x08)
        frame.parse_body(memoryview(b'\x02abc'))
        assert frame.pad_length == 2
        assert frame.data == b'a'

        frame.parse_flags(0)
        frame.parse_body(memoryview(b'abc'))
        assert frame.pad_length == 0
        assert frame.data == b'abc'

    def test_parse_body_unknown_type(self):
        frame = decode_frame(
            b'\x00\x00\x0C\xFF\x00\x00\x00\x00\x01hello world!'
        )
        assert frame.body == b'hello world!'
        assert frame.body_len == 12
        assert frame.stream_id == 1

    def test_can_round_trip_unknown_frames(self):
        frame_data = b'\x00\x00\x0C\xFF\x00\x00\x00\x00\x01hello world!'
        f = decode_frame(frame_data)
        assert f.serialize() == frame_data

    def test_repr(self, monkeypatch):
        f = Frame(0)
        monkeypatch.setattr(Frame, "serialize_body", lambda _: b"body")
        assert repr(f) == (
            "Frame(stream_id=0, flags=[]): <hex:626f6479>"
        )

        f.stream_id = 42
        f.flags = ["END_STREAM", "PADDED"]
        assert repr(f) == (
            "Frame(stream_id=42, flags=['END_STREAM', 'PADDED']): <hex:626f6479>"
        )

        monkeypatch.setattr(Frame, "serialize_body", lambda _: b"A"*25)
        assert repr(f) == (
            "Frame(stream_id=42, flags=['END_STREAM', 'PADDED']): <hex:{}...>".format("41"*10)
        )

    def test_frame_explain(self, capsys):
        d = b'\x00\x00\x08\x00\x01\x00\x00\x00\x01testdata'
        Frame.explain(memoryview(d))
        captured = capsys.readouterr()
        assert captured.out.strip() == "DataFrame(stream_id=1, flags=['END_STREAM']): <hex:7465737464617461>"

    @pytest.mark.parametrize('frame_type', [DataFrame, HeadersFrame, PushPromiseFrame])
    @pytest.mark.parametrize('pad_length', [0, 1, 255])
    @pytest.mark.parametrize('remove_flag', [False, True])
    def test_unpadded_frames_omit_configured_padding(self, frame_type, pad_length, remove_flag):
        # 2026-10-11: A cleared PADDED flag must not turn padding into payload.
        f = frame_type(1, data=b'hello', pad_length=pad_length)
        fixed_length = 0
        if frame_type is HeadersFrame:
            f.flags.add('PRIORITY')
            fixed_length = 5
        elif frame_type is PushPromiseFrame:
            f.promised_stream_id = 2
            fixed_length = 4
        if remove_flag:
            f.flags.add('PADDED')
            assert decode_frame(f.serialize()).data == b'hello'
            f.flags.discard('PADDED')

        wire = f.serialize()
        decoded = decode_frame(wire)
        assert decoded.data == b'hello'
        assert len(wire) - 9 == fixed_length + len(b'hello')
        assert decoded.pad_length == 0
        if frame_type is DataFrame:
            assert f.flow_controlled_length == len(wire) - 9

        f.flags.add('PADDED')
        decoded = decode_frame(f.serialize())
        assert decoded.data == b'hello'
        assert decoded.pad_length == pad_length

    @pytest.mark.parametrize('frame_type', [DataFrame, HeadersFrame])
    def test_unpadded_frames_reuse_exact_bytes(self, frame_type):
        data = b'abc'
        f = frame_type(1, data=data, pad_length=1)

        assert f.serialize_body() is data

    @pytest.mark.parametrize('frame_type', [DataFrame, HeadersFrame])
    def test_unpadded_frames_use_buffer_length_for_bytes_subclasses(self, frame_type):
        class BytesWithCustomLength(bytes):
            def __len__(self) -> int:
                return 0

        f = frame_type(1, data=BytesWithCustomLength(b'abc'))

        wire = f.serialize()
        _, length = Frame.parse_frame_header(wire[:9])

        assert length == 3
        assert wire[9:] == b'abc'

    def test_cannot_parse_invalid_frame_header(self):
        with pytest.raises(InvalidFrameError):
            Frame.parse_frame_header(b'\x00\x00\x08\x00\x01\x00\x00\x00')

    @pytest.mark.parametrize('frame_type', [DataFrame, ContinuationFrame])
    def test_serialize_maximum_frame_length(self, frame_type):
        f = frame_type(1, data=b'x' * 0xFFFFFF)
        wire = f.serialize()

        assert wire[:3] == b'\xFF\xFF\xFF'
        assert f.body_len == len(wire) - 9 == 0xFFFFFF
        assert decode_frame(wire).data == f.data

    @pytest.mark.parametrize('frame_type', [DataFrame, ContinuationFrame])
    @pytest.mark.parametrize('body_length', [0x1000000, 0x1000001])
    def test_serialize_rejects_unrepresentable_frame_length(self, frame_type, body_length):
        f = frame_type(1, data=b'x' * body_length)

        with pytest.raises(InvalidFrameError):
            f.serialize(max_size=body_length)

    @pytest.mark.parametrize("frame", [
        DataFrame(1, data=b"abc"), ExtensionFrame(0xFF, 1, 42, b"abc")
    ])
    def test_serialize_with_negotiated_limit(self, frame):
        wire = frame.serialize(max_size=3)
        assert wire == frame.serialize()
        assert int.from_bytes(wire[:3], "big") == frame.body_len == 3
        assert wire[9:] == b"abc"
        with pytest.raises(InvalidFrameError):
            frame.serialize(max_size=2)

    def test_serialize_length_limit_includes_padding_length_field(self):
        f = DataFrame(1, data=b'x' * 0xFFFFFF, flags=['PADDED'])

        with pytest.raises(InvalidFrameError):
            f.serialize()

    @pytest.mark.parametrize('pad_length', [-1, 256])
    def test_serialize_rejects_out_of_range_padding_length(self, pad_length):
        f = DataFrame(1, data=b'hello', pad_length=pad_length, flags=['PADDED'])

        with pytest.raises(InvalidDataError):
            f.serialize()


class TestDataFrame:
    payload = b'\x00\x00\x08\x00\x01\x00\x00\x00\x01testdata'
    payload_with_padding = (
        b'\x00\x00\x13\x00\x09\x00\x00\x00\x01\x0Atestdata' + b'\0' * 10
    )

    def test_repr(self):
        f = DataFrame(1, b"testdata")
        assert repr(f).endswith("<hex:7465737464617461>")

    def test_data_frame_has_correct_flags(self):
        f = DataFrame(1)
        flags = f.parse_flags(0xFF)
        assert flags == set([
            'END_STREAM', 'PADDED'
        ])

    @pytest.mark.parametrize('data', [
        b'testdata',
        memoryview(b'testdata')
    ])
    def test_data_frame_serializes_properly(self, data):
        f = DataFrame(1)
        f.flags = set(['END_STREAM'])
        f.data = data

        s = f.serialize()
        assert s == self.payload

    def test_data_frame_with_padding_serializes_properly(self):
        f = DataFrame(1)
        f.flags = set(['END_STREAM', 'PADDED'])
        f.data = b'testdata'
        f.pad_length = 10

        s = f.serialize()
        assert s == self.payload_with_padding

    def test_data_frame_parses_properly(self):
        f = decode_frame(self.payload)

        assert isinstance(f, DataFrame)
        assert f.flags == set(['END_STREAM'])
        assert f.pad_length == 0
        assert f.data == b'testdata'
        assert f.body_len == 8

    def test_data_frame_with_padding_parses_properly(self):
        f = decode_frame(self.payload_with_padding)

        assert isinstance(f, DataFrame)
        assert f.flags == set(['END_STREAM', 'PADDED'])
        assert f.pad_length == 10
        assert f.data == b'testdata'
        assert f.body_len == 19

    def test_data_frame_with_invalid_padding_errors(self):
        with pytest.raises(InvalidFrameError):
            decode_frame(self.payload_with_padding[:9])

    def test_data_frame_with_padding_calculates_flow_control_len(self):
        f = DataFrame(1)
        f.flags = set(['PADDED'])
        f.data = b'testdata'
        f.pad_length = 10

        assert f.flow_controlled_length == 19

    def test_data_frame_zero_length_padding_calculates_flow_control_len(self):
        f = DataFrame(1)
        f.flags = set(['PADDED'])
        f.data = b'testdata'
        f.pad_length = 0

        assert f.flow_controlled_length == len(b'testdata') + 1

    def test_data_frame_without_padding_calculates_flow_control_len(self):
        f = DataFrame(1)
        f.data = b'testdata'

        assert f.flow_controlled_length == 8

    def test_data_frame_comes_on_a_stream(self):
        with pytest.raises(InvalidDataError):
            DataFrame(0)

    def test_long_data_frame(self):
        f = DataFrame(1)

        # Use more than 256 bytes of data to force setting higher bits.
        f.data = b'\x01' * 300
        data = f.serialize()

        # The top three bytes should be numerically equal to 300. That means
        # they should read 00 01 2C.
        # The weird double index trick is to ensure this test behaves equally
        # on Python 2 and Python 3.
        assert data[0] == b'\x00'[0]
        assert data[1] == b'\x01'[0]
        assert data[2] == b'\x2C'[0]

    def test_body_length_behaves_correctly(self):
        f = DataFrame(1)

        f.data = b'\x01' * 300

        # Initially the body length is zero. For now this is incidental, but
        # I'm going to test it to ensure that the behaviour is codified. We
        # should change this test if we change that.
        assert f.body_len == 0

        f.serialize()
        assert f.body_len == 300

    def test_data_frame_with_invalid_padding_fails_to_parse(self):
        # This frame has a padding length of 6 bytes, but a total length of
        # only 5.
        data = b'\x00\x00\x05\x00\x0b\x00\x00\x00\x01\x06\x54\x65\x73\x74'

        with pytest.raises(InvalidPaddingError):
            decode_frame(data)

    def test_data_frame_with_no_length_parses(self):
        # Fixes issue with empty data frames raising InvalidPaddingError.
        f = DataFrame(1)
        f.data = b''
        data = f.serialize()

        new_frame = decode_frame(data)
        assert new_frame.data == b''


class TestPriorityFrame:
    payload = b'\x00\x00\x05\x02\x00\x00\x00\x00\x01\x80\x00\x00\x04\x40'

    def test_repr(self):
        f = PriorityFrame(1)
        assert repr(f).endswith("exclusive=False, depends_on=0, stream_weight=0")
        f.exclusive = True
        f.depends_on = 0x04
        f.stream_weight = 64
        assert repr(f).endswith("exclusive=True, depends_on=4, stream_weight=64")

    def test_priority_frame_has_no_flags(self):
        f = PriorityFrame(1)
        flags = f.parse_flags(0xFF)
        assert flags == set()
        assert isinstance(flags, Flags)

    def test_priority_frame_default_serializes_properly(self):
        f = PriorityFrame(1)

        assert f.serialize() == (
            b'\x00\x00\x05\x02\x00\x00\x00\x00\x01\x00\x00\x00\x00\x00'
        )

    def test_priority_frame_with_all_data_serializes_properly(self):
        f = PriorityFrame(1)
        f.depends_on = 0x04
        f.stream_weight = 64
        f.exclusive = True

        assert f.serialize() == self.payload

    def test_priority_frame_with_all_data_parses_properly(self):
        f = decode_frame(self.payload)

        assert isinstance(f, PriorityFrame)
        assert f.flags == set()
        assert f.depends_on == 4
        assert f.stream_weight == 64
        assert f.exclusive is True
        assert f.body_len == 5

    def test_priority_frame_depends_on_high_bit_is_masked(self):
        # depends_on is a 31-bit field: a high bit set by the caller must
        # not silently flip the exclusive flag on serialization
        # (RFC 9113 Section 6.3), mirroring the masking of every other
        # 31-bit field in this module.
        f = PriorityFrame(1)
        f.depends_on = 0x80000004
        f.stream_weight = 64
        f.exclusive = False

        decoded = decode_frame(f.serialize())
        assert decoded.exclusive is False
        assert decoded.depends_on == 4

    @pytest.mark.parametrize('stream_weight', [-1, 256])
    def test_priority_frame_rejects_out_of_range_stream_weight(self, stream_weight):
        f = PriorityFrame(1)
        f.stream_weight = stream_weight

        with pytest.raises(InvalidDataError):
            f.serialize()

    def test_priority_frame_invalid(self):
        with pytest.raises(InvalidFrameError):
            decode_frame(
                b'\x00\x00\x06\x02\x00\x00\x00\x00\x01\x80\x00\x00\x04\x40\xFF'
            )

    def test_priority_frame_comes_on_a_stream(self):
        with pytest.raises(InvalidDataError):
            PriorityFrame(0)

    def test_short_priority_frame_errors(self):
        with pytest.raises(InvalidFrameError):
            decode_frame(self.payload[:-2])


class TestRstStreamFrame:
    def test_repr(self):
        f = RstStreamFrame(1)
        assert repr(f).endswith("error_code=0")
        f.error_code = 420
        assert repr(f).endswith("error_code=420")

    def test_rst_stream_frame_has_no_flags(self):
        f = RstStreamFrame(1)
        flags = f.parse_flags(0xFF)
        assert not flags
        assert isinstance(flags, Flags)

    def test_rst_stream_frame_serializes_properly(self):
        f = RstStreamFrame(1)
        f.error_code = 420

        s = f.serialize()
        assert s == b'\x00\x00\x04\x03\x00\x00\x00\x00\x01\x00\x00\x01\xa4'

    def test_rst_stream_frame_parses_properly(self):
        s = b'\x00\x00\x04\x03\x00\x00\x00\x00\x01\x00\x00\x01\xa4'
        f = decode_frame(s)

        assert isinstance(f, RstStreamFrame)
        assert f.flags == set()
        assert f.error_code == 420
        assert f.body_len == 4

    def test_rst_stream_frame_comes_on_a_stream(self):
        with pytest.raises(InvalidDataError):
            RstStreamFrame(0)

    def test_rst_stream_frame_must_have_body_length_four(self):
        f = RstStreamFrame(1)
        with pytest.raises(InvalidFrameError):
            f.parse_body(b'\x01')


class TestSettingsFrame:
    serialized = (
        b'\x00\x00\x30\x04\x01\x00\x00\x00\x00' +  # Frame header
        b'\x00\x01\x00\x00\x10\x00' +              # HEADER_TABLE_SIZE
        b'\x00\x02\x00\x00\x00\x00' +              # ENABLE_PUSH
        b'\x00\x03\x00\x00\x00\x64' +              # MAX_CONCURRENT_STREAMS
        b'\x00\x04\x00\x00\xFF\xFF' +              # INITIAL_WINDOW_SIZE
        b'\x00\x05\x00\x00\x40\x00' +              # MAX_FRAME_SIZE
        b'\x00\x06\x00\x00\xFF\xFF' +              # MAX_HEADER_LIST_SIZE
        b'\x00\x08\x00\x00\x00\x01'                # ENABLE_CONNECT_PROTOCOL
        b'\x00\x09\x00\x00\x00\x01'                # NO_RFC7540_PRIORITIES
    )

    settings = {
        SettingsFrame.HEADER_TABLE_SIZE: 4096,
        SettingsFrame.ENABLE_PUSH: 0,
        SettingsFrame.MAX_CONCURRENT_STREAMS: 100,
        SettingsFrame.INITIAL_WINDOW_SIZE: 65535,
        SettingsFrame.MAX_FRAME_SIZE: 16384,
        SettingsFrame.MAX_HEADER_LIST_SIZE: 65535,
        SettingsFrame.ENABLE_CONNECT_PROTOCOL: 1,
        SettingsFrame.NO_RFC7540_PRIORITIES: 1,
    }

    def test_repr(self):
        f = SettingsFrame()
        assert repr(f).endswith("settings={}")
        f.settings[SettingsFrame.MAX_FRAME_SIZE] = 16384
        assert repr(f).endswith("settings={5: 16384}")

    def test_settings_frame_has_only_one_flag(self):
        f = SettingsFrame()
        flags = f.parse_flags(0xFF)
        assert flags == set(['ACK'])

    def test_settings_frame_serializes_properly(self):
        f = SettingsFrame()
        f.settings = self.settings

        s = f.serialize()
        # The malformed fixture used by the parser tests has ACK set.
        assert s == self.serialized[:4] + b"\x00" + self.serialized[5:]

    @pytest.mark.parametrize(
        'make_flags', [list, tuple, iter, lambda flags: (flag for flag in flags)],
        ids=['list', 'tuple', 'iterator', 'generator'],
    )
    def test_settings_frame_with_settings(self, make_flags):
        f = SettingsFrame(settings=self.settings, flags=make_flags([]))
        assert f.settings == self.settings
        parsed = decode_frame(f.serialize())
        assert parsed.settings == self.settings
        assert parsed.flags == set()

    def test_settings_offsets_are_relative_to_body_view(self):
        body = memoryview(self.serialized)[9:]
        frame = SettingsFrame()
        frame.parse_body(body)
        assert frame.settings == self.settings

        with pytest.raises(InvalidFrameError):
            SettingsFrame().parse_body(body[:-1])

    def test_settings_frame_without_settings(self):
        f = SettingsFrame()
        assert f.settings == {}

    @pytest.mark.parametrize(
        'make_flags', [list, tuple, iter, lambda flags: (flag for flag in flags)],
        ids=['list', 'tuple', 'iterator', 'generator'],
    )
    @pytest.mark.parametrize('settings', [None, {}])
    def test_settings_frame_with_ack(self, make_flags, settings):
        f = SettingsFrame(settings=settings, flags=make_flags(['ACK']))
        assert 'ACK' in f.flags
        assert f.serialize() == b'\x00\x00\x00\x04\x01\x00\x00\x00\x00'
        parsed = decode_frame(f.serialize())
        assert parsed.flags == set(['ACK'])
        assert parsed.settings == {}
        assert parsed.body_len == 0

    @pytest.mark.parametrize(
        'make_flags', [list, tuple, iter, lambda flags: (flag for flag in flags)],
        ids=['list', 'tuple', 'iterator', 'generator'],
    )
    def test_settings_frame_ack_and_settings(self, make_flags):
        with pytest.raises(
            InvalidDataError, match='Settings must be empty if ACK flag is set.',
        ):
            SettingsFrame(settings=self.settings, flags=make_flags(['ACK']))

    def test_settings_frame_rechecks_ack_before_serializing(self):
        frame = SettingsFrame()
        frame.settings[SettingsFrame.HEADER_TABLE_SIZE] = 4096
        frame.flags.add('ACK')

        with pytest.raises(InvalidDataError, match='Settings must be empty'):
            frame.serialize()

    def test_settings_frame_rejects_ack_payload(self):
        with pytest.raises(InvalidDataError):
            decode_frame(self.serialized)

    def test_settings_frame_parses_properly(self):
        # unset the ACK flag to allow correct parsing
        data = self.serialized[:4] + b"\x00" + self.serialized[5:]

        f = decode_frame(data)

        assert isinstance(f, SettingsFrame)
        assert f.flags == set()
        assert f.settings == self.settings
        assert f.body_len == 48

    def test_settings_frame_invalid_body_length(self):
        with pytest.raises(InvalidFrameError):
            decode_frame(
                b'\x00\x00\x2A\x04\x00\x00\x00\x00\x00\xFF\xFF\xFF\xFF'
            )

    @pytest.mark.parametrize(
        'setting,value,error_code',
        [
            # ENABLE_PUSH must be 0 or 1 (RFC 9113 Section 6.5.2).
            (SettingsFrame.ENABLE_PUSH, 2, 0x1),
            # INITIAL_WINDOW_SIZE must not exceed 2^31 - 1
            # (FLOW_CONTROL_ERROR, 0x3).
            (SettingsFrame.INITIAL_WINDOW_SIZE, 2**31, 0x3),
            # MAX_FRAME_SIZE must be within [2^14, 2^24 - 1].
            (SettingsFrame.MAX_FRAME_SIZE, 16383, 0x1),
            (SettingsFrame.MAX_FRAME_SIZE, 16777216, 0x1),
            # ENABLE_CONNECT_PROTOCOL must be 0 or 1 (RFC 8441 Section 3).
            (SettingsFrame.ENABLE_CONNECT_PROTOCOL, 2, 0x1),
            # NO_RFC7540_PRIORITIES must be 0 or 1.
            (SettingsFrame.NO_RFC7540_PRIORITIES, 2, 0x1),
        ],
    )
    @pytest.mark.parametrize('operation', ['parse', 'serialize'])
    def test_settings_frame_rejects_out_of_range_values(
        self, setting, value, error_code, operation,
    ):
        f = SettingsFrame()
        f.settings[setting] = value

        with pytest.raises(InvalidDataError) as excinfo:
            if operation == 'parse':
                SettingsFrame().parse_body(memoryview(struct.pack('!HL', setting, value)))
            else:
                f.serialize()

        assert excinfo.value.error_code == error_code

    @pytest.mark.parametrize(
        'setting,value',
        [
            (SettingsFrame.ENABLE_PUSH, 0),
            (SettingsFrame.ENABLE_PUSH, 1),
            (SettingsFrame.INITIAL_WINDOW_SIZE, 0),
            (SettingsFrame.INITIAL_WINDOW_SIZE, 2**31 - 1),
            (SettingsFrame.MAX_FRAME_SIZE, 16384),
            (SettingsFrame.MAX_FRAME_SIZE, 16777215),
            (SettingsFrame.ENABLE_CONNECT_PROTOCOL, 0),
            (SettingsFrame.ENABLE_CONNECT_PROTOCOL, 1),
            (SettingsFrame.NO_RFC7540_PRIORITIES, 0),
            (SettingsFrame.NO_RFC7540_PRIORITIES, 1),
        ],
    )
    def test_settings_frame_accepts_boundary_values(self, setting, value):
        f = SettingsFrame()
        f.settings[setting] = value

        parsed = decode_frame(f.serialize())
        assert parsed.settings == {setting: value}

    def test_settings_frame_duplicate_id_last_value_wins(self):
        # Duplicate setting identifiers: the last value wins and is the
        # one validated (RFC 9113 Section 6.5).
        data = (
            b'\x00\x00\x0C\x04\x00\x00\x00\x00\x00'
            b'\x00\x02\x00\x00\x00\x02'
            b'\x00\x02\x00\x00\x00\x01'
        )
        parsed = decode_frame(data)
        assert parsed.settings == {SettingsFrame.ENABLE_PUSH: 1}

    def test_settings_frames_never_have_streams(self):
        with pytest.raises(InvalidDataError):
            SettingsFrame(1)

    def test_short_settings_frame_errors(self):
        with pytest.raises(InvalidDataError):
            decode_frame(self.serialized[:-2])

    def test_settings_frame_with_large_setting_ids(self):
        f = SettingsFrame()
        f.settings[0xFFFE] = 12345
        f.settings[0xFFFF] = 54321

        s = f.serialize()
        new_f = decode_frame(s)

        assert new_f.settings[0xFFFE] == 12345
        assert new_f.settings[0xFFFF] == 54321

    def test_settings_reparse_clears_previous_entries(self):
        f = SettingsFrame()
        f.parse_body(memoryview(struct.pack('!HL', SettingsFrame.ENABLE_PUSH, 1)))
        f.parse_body(memoryview(b''))
        assert f.settings == {}

    def test_settings_frame_serializes_with_large_setting_ids(self):
        f = SettingsFrame()
        f.settings[0xFFFE] = 12345
        f.settings[0xFFFF] = 54321

        s = f.serialize()
        assert s == (
            b'\x00\x00\x0C\x04\x00\x00\x00\x00\x00' +  # Frame header
            b'\xFF\xFE\x00\x00\x30\x39' +              # Setting ID 0xFFFE
            b'\xFF\xFF\x00\x00\xd4\x31'                # Setting ID 0xFFFF
        )


class TestPushPromiseFrame:
    def test_repr(self):
        f = PushPromiseFrame(1)
        assert repr(f).endswith("promised_stream_id=0, data=None")
        f.promised_stream_id = 4
        f.data = b"testdata"
        assert repr(f).endswith("promised_stream_id=4, data=<hex:7465737464617461>")

    def test_push_promise_frame_flags(self):
        f = PushPromiseFrame(1)
        flags = f.parse_flags(0xFF)

        assert flags == set(['END_HEADERS', 'PADDED'])

    def test_push_promise_frame_serializes_properly(self):
        f = PushPromiseFrame(1)
        f.flags = set(['END_HEADERS'])
        f.promised_stream_id = 4
        f.data = b'hello world'

        s = f.serialize()
        assert s == (
            b'\x00\x00\x0F\x05\x04\x00\x00\x00\x01' +
            b'\x00\x00\x00\x04' +
            b'hello world'
        )

    def test_push_promise_frame_parses_properly(self):
        s = (
            b'\x00\x00\x0F\x05\x04\x00\x00\x00\x01' +
            b'\x00\x00\x00\x04' +
            b'hello world'
        )
        f = decode_frame(s)

        assert isinstance(f, PushPromiseFrame)
        assert f.flags == set(['END_HEADERS'])
        assert f.promised_stream_id == 4
        assert f.data == b'hello world'
        assert f.body_len == 15

    def test_push_promise_frame_with_padding(self):
        s = (
            b'\x00\x00\x17\x05\x0C\x00\x00\x00\x01' +
            b'\x07\x00\x00\x00\x04' +
            b'hello world' +
            b'padding'
        )
        f = decode_frame(s)

        assert isinstance(f, PushPromiseFrame)
        assert f.flags == set(['END_HEADERS', 'PADDED'])
        assert f.promised_stream_id == 4
        assert f.data == b'hello world'
        assert f.body_len == 23

    def test_push_promise_frame_with_invalid_padding_fails_to_parse(self):
        # This frame has a padding length of 6 bytes, but a total length of
        # only 5.
        data = b'\x00\x00\x05\x05\x08\x00\x00\x00\x01\x06\x54\x65\x73\x74'

        with pytest.raises(InvalidPaddingError):
            decode_frame(data)

    def test_push_promise_frame_with_no_length_parses(self):
        # Fixes issue with empty data frames raising InvalidPaddingError.
        f = PushPromiseFrame(1, 2)
        f.data = b''
        data = f.serialize()

        new_frame = decode_frame(data)
        assert new_frame.data == b''

    @pytest.mark.parametrize('stream_id, promised_stream_id', [
        (1, 0),
        (1, 3),
        # The promised stream must be idle (RFC 9113 Sections 5.1.1, 6.6);
        # the associated stream already exists, so promising it is invalid.
        (2, 2),
    ])
    def test_push_promise_frame_invalid(self, stream_id, promised_stream_id):
        data = (
            b'\x00\x00\x04\x05\x00' +
            struct.pack('!L', stream_id) +
            struct.pack('!L', promised_stream_id)
        )
        with pytest.raises(InvalidDataError):
            decode_frame(data)

    @pytest.mark.parametrize('stream_id, promised_stream_id', [
        (1, 0),
        (1, 0x80000000),
        (1, 3),
        (2, 2),
    ])
    def test_push_promise_frame_invalid_serialization_errors(self, stream_id, promised_stream_id):
        f = PushPromiseFrame(stream_id, promised_stream_id)
        with pytest.raises(InvalidDataError):
            f.serialize()

    def test_short_push_promise_errors(self):
        s = (
            b'\x00\x00\x0F\x05\x04\x00\x00\x00\x01' +
            b'\x00\x00\x00'  # One byte short
        )

        with pytest.raises(InvalidFrameError):
            decode_frame(s)

    def test_push_promise_padding_cannot_exceed_payload_area(self):
        # PADDED = 1 byte, promised stream ID = 4 bytes, padding = 10 bytes.
        data = b'\x00\x00\x0E\x05\x08\x00\x00\x00\x01\x0A\x00\x00\x00\x02' + b'x'*9
        with pytest.raises(InvalidPaddingError):
            decode_frame(data)


class TestPingFrame:
    def test_repr(self):
        f = PingFrame()
        assert repr(f).endswith("opaque_data=b''")
        f.opaque_data = b'hello'
        assert repr(f).endswith("opaque_data=b'hello'")

    def test_ping_frame_has_only_one_flag(self):
        f = PingFrame()
        flags = f.parse_flags(0xFF)

        assert flags == set(['ACK'])

    def test_ping_frame_serializes_properly(self):
        f = PingFrame()
        f.parse_flags(0xFF)
        f.opaque_data = b'\x01\x02'

        s = f.serialize()
        assert s == (
            b'\x00\x00\x08\x06\x01\x00\x00\x00\x00\x01\x02\x00\x00\x00\x00\x00'
            b'\x00'
        )

    def test_no_more_than_8_octets(self):
        f = PingFrame()
        f.opaque_data = b'\x01\x02\x03\x04\x05\x06\x07\x08\x09'

        with pytest.raises(InvalidFrameError):
            f.serialize()

    def test_ping_frame_parses_properly(self):
        s = (
            b'\x00\x00\x08\x06\x01\x00\x00\x00\x00\x01\x02\x00\x00\x00\x00\x00'
            b'\x00'
        )
        f = decode_frame(s)

        assert isinstance(f, PingFrame)
        assert f.flags == set(['ACK'])
        assert f.opaque_data == b'\x01\x02\x00\x00\x00\x00\x00\x00'
        assert f.body_len == 8

    def test_ping_frame_never_has_a_stream(self):
        with pytest.raises(InvalidDataError):
            PingFrame(1)

    def test_ping_frame_has_no_more_than_body_length_8(self):
        f = PingFrame()
        with pytest.raises(InvalidFrameError):
            f.parse_body(b'\x01\x02\x03\x04\x05\x06\x07\x08\x09')

    def test_ping_frame_has_no_less_than_body_length_8(self):
        f = PingFrame()
        with pytest.raises(InvalidFrameError):
            f.parse_body(b'\x01\x02\x03\x04\x05\x06\x07')


class TestGoAwayFrame:
    def test_repr(self):
        f = GoAwayFrame()
        assert repr(f).endswith("last_stream_id=0, error_code=0, additional_data=b''")
        f.last_stream_id = 64
        f.error_code = 32
        f.additional_data = b'hello'
        assert repr(f).endswith("last_stream_id=64, error_code=32, additional_data=b'hello'")

    def test_go_away_has_no_flags(self):
        f = GoAwayFrame()
        flags = f.parse_flags(0xFF)

        assert not flags
        assert isinstance(flags, Flags)

    def test_goaway_serializes_properly(self):
        f = GoAwayFrame()
        f.last_stream_id = 64
        f.error_code = 32
        f.additional_data = b'hello'

        s = f.serialize()
        assert s == (
            b'\x00\x00\x0D\x07\x00\x00\x00\x00\x00' +  # Frame header
            b'\x00\x00\x00\x40' +                      # Last Stream ID
            b'\x00\x00\x00\x20' +                      # Error Code
            b'hello'                                   # Additional data
        )

    def test_goaway_frame_parses_properly(self):
        s = (
            b'\x00\x00\x0D\x07\x00\x00\x00\x00\x00' +  # Frame header
            b'\x00\x00\x00\x40' +                      # Last Stream ID
            b'\x00\x00\x00\x20' +                      # Error Code
            b'hello'                                   # Additional data
        )
        f = decode_frame(s)

        assert isinstance(f, GoAwayFrame)
        assert f.flags == set()
        assert f.additional_data == b'hello'
        assert f.body_len == 13

        s = (
            b'\x00\x00\x08\x07\x00\x00\x00\x00\x00' +  # Frame header
            b'\x00\x00\x00\x40' +                      # Last Stream ID
            b'\x00\x00\x00\x20' +                      # Error Code
            b''                                        # Additional data
        )
        f = decode_frame(s)

        assert isinstance(f, GoAwayFrame)
        assert f.flags == set()
        assert f.additional_data == b''
        assert f.body_len == 8

    def test_goaway_frame_never_has_a_stream(self):
        with pytest.raises(InvalidDataError):
            GoAwayFrame(1)

    def test_short_goaway_frame_errors(self):
        s = (
            b'\x00\x00\x0D\x07\x00\x00\x00\x00\x00' +  # Frame header
            b'\x00\x00\x00\x40' +                      # Last Stream ID
            b'\x00\x00\x00'                            # short Error Code
        )
        with pytest.raises(InvalidFrameError):
            decode_frame(s)

    def test_goaway_frame_with_reserved_bit_set_parses_properly(self):
        s = (
            b'\x00\x00\x0D\x07\x00\x00\x00\x00\x00' +  # Frame header
            b'\x80\x00\x00\x40' +                      # Last Stream ID with reserved bit set
            b'\x00\x00\x00\x20' +                      # Error Code
            b'hello'                                   # Additional data
        )
        f = decode_frame(s)

        assert isinstance(f, GoAwayFrame)
        assert f.flags == set()
        assert f.additional_data == b'hello'
        assert f.body_len == 13
        assert f.last_stream_id == 64

    def test_goaway_frame_with_reserved_bit_set_serializes_properly(self):
        f = GoAwayFrame()
        f.last_stream_id = 64
        f.error_code = 32
        f.additional_data = b'hello'

        s = f.serialize()
        assert s == (
            b'\x00\x00\x0D\x07\x00\x00\x00\x00\x00' +  # Frame header
            b'\x00\x00\x00\x40' +                      # Last Stream ID
            b'\x00\x00\x00\x20' +                      # Error Code
            b'hello'                                   # Additional data
        )

    def test_goaway_reparse_clears_additional_data(self):
        f = GoAwayFrame()
        f.parse_body(memoryview(b'\x00\x00\x00\x40\x00\x00\x00\x20hello'))
        f.parse_body(memoryview(b'\x00\x00\x00\x40\x00\x00\x00\x20'))
        assert f.additional_data == b''


class TestWindowUpdateFrame:
    def test_repr(self):
        f = WindowUpdateFrame(0)
        assert repr(f).endswith("window_increment=0")
        f.stream_id = 1
        f.window_increment = 512
        assert repr(f).endswith("window_increment=512")

    def test_window_update_has_no_flags(self):
        f = WindowUpdateFrame(0)
        flags = f.parse_flags(0xFF)

        assert not flags
        assert isinstance(flags, Flags)

    def test_window_update_serializes_properly(self):
        f = WindowUpdateFrame(0)
        f.window_increment = 512

        s = f.serialize()
        assert s == b'\x00\x00\x04\x08\x00\x00\x00\x00\x00\x00\x00\x02\x00'

    def test_windowupdate_frame_parses_properly(self):
        s = b'\x00\x00\x04\x08\x00\x00\x00\x00\x00\x00\x00\x02\x00'
        f = decode_frame(s)

        assert isinstance(f, WindowUpdateFrame)
        assert f.flags == set()
        assert f.window_increment == 512
        assert f.body_len == 4

    def test_short_windowupdate_frame_errors(self):
        s = b'\x00\x00\x04\x08\x00\x00\x00\x00\x00\x00\x00\x02'  # -1 byte
        with pytest.raises(InvalidFrameError):
            decode_frame(s)

        s = b'\x00\x00\x05\x08\x00\x00\x00\x00\x00\x00\x00\x00\x00\x02'
        with pytest.raises(InvalidFrameError):
            decode_frame(s)

        with pytest.raises(InvalidDataError):
            decode_frame(WindowUpdateFrame(0).serialize())

        with pytest.raises(InvalidDataError):
            decode_frame(WindowUpdateFrame(2**31).serialize())

    @pytest.mark.parametrize('increment', [0, -1, 2**31, 2**32])
    def test_window_update_invalid_increment_serialization_errors(self, increment):
        # RFC 9113 Section 6.9: the increment is a 31-bit value and 0 is a
        # PROTOCOL_ERROR. Parsing already rejects these; serializing must
        # not silently mask them into a different (or invalid) increment.
        f = WindowUpdateFrame(1)
        f.window_increment = increment
        with pytest.raises(InvalidDataError):
            f.serialize()

    def test_window_update_frame_with_reserved_bit_set_parses_properly(self):
        s = b'\x00\x00\x04\x08\x00\x00\x00\x00\x80\x00\x00\x02\x00'
        f = decode_frame(s)

        assert isinstance(f, WindowUpdateFrame)
        assert f.flags == set()
        assert f.window_increment == 512
        assert f.body_len == 4

    def test_window_update_frame_with_reserved_bit_set_serializes_properly(self):
        f = WindowUpdateFrame(0)
        f.window_increment = 512

        s = f.serialize()
        assert s == b'\x00\x00\x04\x08\x00\x00\x00\x00\x00\x00\x00\x02\x00'


class TestHeadersFrame:
    def test_repr(self):
        f = HeadersFrame(1)
        assert repr(f).endswith("exclusive=False, depends_on=0, stream_weight=0, data=None")
        f.data = b'hello'
        f.exclusive = True
        f.depends_on = 42
        f.stream_weight = 64
        assert repr(f).endswith("exclusive=True, depends_on=42, stream_weight=64, data=<hex:68656c6c6f>")

    def test_headers_frame_flags(self):
        f = HeadersFrame(1)
        flags = f.parse_flags(0xFF)

        assert flags == set(['END_STREAM', 'END_HEADERS',
                             'PADDED', 'PRIORITY'])

    def test_headers_frame_serializes_properly(self):
        f = HeadersFrame(1)
        f.flags = set(['END_STREAM', 'END_HEADERS'])
        f.data = b'hello world'

        s = f.serialize()
        assert s == (
            b'\x00\x00\x0B\x01\x05\x00\x00\x00\x01' +
            b'hello world'
        )

    def test_headers_frame_parses_properly(self):
        s = (
            b'\x00\x00\x0B\x01\x05\x00\x00\x00\x01' +
            b'hello world'
        )
        f = decode_frame(s)

        assert isinstance(f, HeadersFrame)
        assert f.flags == set(['END_STREAM', 'END_HEADERS'])
        assert f.data == b'hello world'
        assert f.body_len == 11

    def test_headers_frame_with_priority_parses_properly(self):
        # This test also tests that we can receive a HEADERS frame with no
        # actual headers on it. This is technically possible.
        s = (
            b'\x00\x00\x05\x01\x20\x00\x00\x00\x01' +
            b'\x80\x00\x00\x04\x40'
        )
        f = decode_frame(s)

        assert isinstance(f, HeadersFrame)
        assert f.flags == set(['PRIORITY'])
        assert f.data == b''
        assert f.depends_on == 4
        assert f.stream_weight == 64
        assert f.exclusive is True
        assert f.body_len == 5

    def test_headers_frame_reparse_without_priority_clears_priority_fields(self):
        f = HeadersFrame(1)
        f.parse_flags(0x20)
        f.parse_body(memoryview(b'\x80\x00\x00\x04\x40'))
        assert (f.depends_on, f.stream_weight, f.exclusive) == (4, 64, True)

        f.parse_flags(0)
        f.parse_body(memoryview(b'headers'))

        assert (f.depends_on, f.stream_weight, f.exclusive) == (0, 0, False)
        assert f.data == b'headers'

    def test_headers_frame_with_priority_serializes_properly(self):
        # This test also tests that we can receive a HEADERS frame with no
        # actual headers on it. This is technically possible.
        s = (
            b'\x00\x00\x05\x01\x20\x00\x00\x00\x01' +
            b'\x80\x00\x00\x04\x40'
        )
        f = HeadersFrame(1)
        f.flags = set(['PRIORITY'])
        f.data = b''
        f.depends_on = 4
        f.stream_weight = 64
        f.exclusive = True

        assert f.serialize() == s

    def test_headers_frame_with_invalid_padding_fails_to_parse(self):
        # This frame has a padding length of 6 bytes, but a total length of
        # only 5.
        data = b'\x00\x00\x05\x01\x08\x00\x00\x00\x01\x06\x54\x65\x73\x74'

        with pytest.raises(InvalidPaddingError):
            decode_frame(data)

    def test_headers_frame_with_no_length_parses(self):
        # Fixes issue with empty data frames raising InvalidPaddingError.
        f = HeadersFrame(1)
        f.data = b''
        data = f.serialize()

        new_frame = decode_frame(data)
        assert new_frame.data == b''


class TestContinuationFrame:
    def test_repr(self):
        f = ContinuationFrame(1)
        assert repr(f).endswith("data=None")
        f.data = b'hello'
        assert repr(f).endswith("data=<hex:68656c6c6f>")

    def test_continuation_frame_flags(self):
        f = ContinuationFrame(1)
        flags = f.parse_flags(0xFF)

        assert flags == set(['END_HEADERS'])

    def test_continuation_frame_serializes(self):
        f = ContinuationFrame(1)
        f.parse_flags(0x04)
        f.data = b'hello world'

        s = f.serialize()
        assert s == (
            b'\x00\x00\x0B\x09\x04\x00\x00\x00\x01' +
            b'hello world'
        )

    def test_continuation_frame_parses_properly(self):
        s = b'\x00\x00\x0B\x09\x04\x00\x00\x00\x01hello world'
        f = decode_frame(s)

        assert isinstance(f, ContinuationFrame)
        assert f.flags == set(['END_HEADERS'])
        assert f.data == b'hello world'
        assert f.body_len == 11


class TestAltSvcFrame:
    payload_with_origin = (
        b'\x00\x00\x31'  # Length
        b'\x0A'  # Type
        b'\x00'  # Flags
        b'\x00\x00\x00\x00'  # Stream ID
        b'\x00\x0B'  # Origin len
        b'example.com'  # Origin
        b'h2="alt.example.com:8000", h2=":443"'  # Field Value
    )
    payload_without_origin = (
        b'\x00\x00\x13'  # Length
        b'\x0A'  # Type
        b'\x00'  # Flags
        b'\x00\x00\x00\x01'  # Stream ID
        b'\x00\x00'  # Origin len
        b''  # Origin
        b'h2=":8000"; ma=60'  # Field Value
    )
    payload_with_origin_and_stream = (
        b'\x00\x00\x36'  # Length
        b'\x0A'  # Type
        b'\x00'  # Flags
        b'\x00\x00\x00\x01'  # Stream ID
        b'\x00\x0B'  # Origin len
        b'example.com'  # Origin
        b'Alt-Svc: h2=":443"; ma=2592000; persist=1'  # Field Value
    )

    def test_repr(self):
        f = AltSvcFrame(0)
        assert repr(f).endswith("origin=b'', field=b''")
        f.field = b'h2="alt.example.com:8000", h2=":443"'
        assert repr(f).endswith("origin=b'', field=b'h2=\"alt.example.com:8000\", h2=\":443\"'")
        f.origin = b'example.com'
        assert repr(f).endswith("origin=b'example.com', field=b'h2=\"alt.example.com:8000\", h2=\":443\"'")

    def test_altsvc_frame_flags(self):
        f = AltSvcFrame(0)
        flags = f.parse_flags(0xFF)

        assert flags == set()

    def test_altsvc_frame_with_origin_serializes_properly(self):
        f = AltSvcFrame(0)
        f.origin = b'example.com'
        f.field = b'h2="alt.example.com:8000", h2=":443"'

        s = f.serialize()
        assert s == self.payload_with_origin

    def test_altsvc_frame_with_origin_parses_properly(self):
        f = decode_frame(self.payload_with_origin)

        assert isinstance(f, AltSvcFrame)
        assert f.origin == b'example.com'
        assert f.field == b'h2="alt.example.com:8000", h2=":443"'
        assert f.body_len == 49
        assert f.stream_id == 0

    def test_altsvc_frame_without_origin_serializes_properly(self):
        f = AltSvcFrame(1, origin=b'', field=b'h2=":8000"; ma=60')
        s = f.serialize()
        assert s == self.payload_without_origin

    def test_altsvc_frame_without_origin_parses_properly(self):
        f = decode_frame(self.payload_without_origin)

        assert isinstance(f, AltSvcFrame)
        assert f.origin == b''
        assert f.field == b'h2=":8000"; ma=60'
        assert f.body_len == 19
        assert f.stream_id == 1

    def test_altsvc_frame_with_origin_and_stream_serializes_properly(self):
        # This frame is not valid, but we allow it to be serialized anyway.
        f = AltSvcFrame(1)
        f.origin = b'example.com'
        f.field = b'Alt-Svc: h2=":443"; ma=2592000; persist=1'

        assert f.serialize() == self.payload_with_origin_and_stream

    def test_short_altsvc_frame_errors(self):
        with pytest.raises(InvalidFrameError):
            decode_frame(self.payload_with_origin[:12])

        with pytest.raises(InvalidFrameError):
            decode_frame(self.payload_with_origin[:10])

    def test_altsvc_with_unicode_origin_fails(self):
        with pytest.raises(InvalidDataError):
            AltSvcFrame(
                stream_id=0, origin=u'hello', field=b'h2=":8000"; ma=60'

            )

    def test_altsvc_with_unicode_field_fails(self):
        with pytest.raises(InvalidDataError):
            AltSvcFrame(
                stream_id=0, origin=b'hello', field=u'h2=":8000"; ma=60'
            )

    def test_altsvc_origin_and_stream_id_must_be_mutually_exclusive(self):
        with pytest.raises(InvalidDataError):
            decode_frame(self.payload_with_origin_and_stream)


class TestOriginFrame:
    payload = (
        b'\x00\x00\x2E\x0C\x00\x00\x00\x00\x00' +  # Frame header
        b'\x00\x13https://example.com' +
        b'\x00\x17https://www.example.com'
    )

    def test_repr(self):
        f = OriginFrame()
        assert repr(f).endswith("origin_entries=[]")
        f.origin_entries = ['https://example.com']
        assert repr(f).endswith("origin_entries=['https://example.com']")

    def test_origin_frame_has_no_flags(self):
        f = OriginFrame()
        flags = f.parse_flags(0xFF)

        assert not flags
        assert isinstance(flags, Flags)

    def test_origin_frame_serializes_properly(self):
        f = OriginFrame()
        f.origin_entries = ['https://example.com', 'https://www.example.com']

        assert f.serialize() == self.payload

    def test_origin_frame_parses_properly(self):
        f = decode_frame(self.payload)

        assert isinstance(f, OriginFrame)
        assert f.flags == set()
        assert f.origin_entries == ['https://example.com', 'https://www.example.com']
        assert f.body_len == 46

    def test_origin_frame_with_no_entries_parses_properly(self):
        f = decode_frame(b'\x00\x00\x00\x0C\x00\x00\x00\x00\x00')

        assert isinstance(f, OriginFrame)
        assert f.origin_entries == []
        assert f.body_len == 0

    def test_origin_frame_parses_ports_and_ipv6_origins(self):
        origins = ['https://example.com:8443', 'https://[::1]:8443', 'http://example.org']
        body = b''.join(struct.pack('!H', len(origin)) + origin.encode('ascii') for origin in origins)
        data = len(body).to_bytes(3, 'big') + b'\x0C\x00\x00\x00\x00\x00' + body
        f = decode_frame(data)

        assert f.origin_entries == origins

    def test_origin_frame_reparse_replaces_entries(self):
        f = OriginFrame(origin_entries=['https://stale.example'])
        body = memoryview(b'\x00\x13https://example.com')

        f.parse_body(body)
        assert f.origin_entries == ['https://example.com']

        f.parse_body(body)
        assert f.origin_entries == ['https://example.com']

    def test_origin_frame_never_has_a_stream(self):
        with pytest.raises(InvalidDataError):
            OriginFrame(1)

    @pytest.mark.parametrize('flag_byte', [0x01, 0x0F, 0xF0])
    def test_origin_frame_preserves_raw_flags(self, flag_byte):
        data = b'\x00\x00\x00\x0C' + bytes([flag_byte]) + b'\x00\x00\x00\x00'
        f = decode_frame(data)

        assert f.flags == set()
        assert f.flag_byte == flag_byte
        assert (f.flag_byte & OriginFrame.RESERVED_FLAGS) == (flag_byte & 0x0F)

    @pytest.mark.parametrize('invalid_origin', [
        b'\xff',
        b'https://exa\xffmple.com',
    ])
    def test_origin_frame_ignores_non_ascii_origin_entries(self, invalid_origin):
        body = (
            struct.pack('!H', len(invalid_origin)) + invalid_origin +
            b'\x00\x13https://example.com'
        )
        data = len(body).to_bytes(3, 'big') + b'\x0C\x00\x00\x00\x00\x00' + body
        f = decode_frame(data)

        assert f.origin_entries == ['https://example.com']

    def test_origin_frame_does_not_validate_origin_serialization(self):
        # Origin serialization validation is left to library users.
        origins = ['not-an-origin', '', 'https://*.example.com']
        body = b''.join(struct.pack('!H', len(origin)) + origin.encode('ascii') for origin in origins)
        data = len(body).to_bytes(3, 'big') + b'\x0C\x00\x00\x00\x00\x00' + body
        f = decode_frame(data)

        assert f.origin_entries == origins

    def test_origin_frame_with_truncated_origin_fails(self):
        # Declares an origin length of 5 bytes, but only 3 are present.
        data = b'\x00\x00\x05\x0C\x00\x00\x00\x00\x00\x00\x05abc'
        with pytest.raises(InvalidFrameError):
            decode_frame(data)

    def test_origin_frame_with_incomplete_origin_length_fails(self):
        # Body only has a single byte, too short for the 16-bit length.
        data = b'\x00\x00\x01\x0C\x00\x00\x00\x00\x00\x00'
        with pytest.raises(InvalidFrameError):
            decode_frame(data)


class TestPriorityUpdateFrame:
    # RFC 9218, Section 7.1:
    # Length=10, Type=0x10, Unused Flags=0, Stream Identifier=0,
    # Reserved=0, Prioritized Stream ID=4, Priority Field Value="u=1, i"
    payload = (
        b'\x00\x00\x0A\x10\x00\x00\x00\x00\x00' +  # Frame header
        b'\x00\x00\x00\x04' +                      # Prioritized Stream ID
        b'u=1, i'                                  # Priority Field Value
    )

    def test_frame_type_and_stream_association(self):
        assert PriorityUpdateFrame.type == 0x10
        assert PriorityUpdateFrame.stream_association == "no-stream"

    def test_repr(self):
        f = PriorityUpdateFrame()
        assert repr(f).endswith("stream_id=0, prioritized_stream_id=0, priority_field_value=")
        f.prioritized_stream_id = 4
        f.priority_field_value = 'u=1, i'
        assert repr(f).endswith("stream_id=0, prioritized_stream_id=4, priority_field_value=u=1, i")

    def test_priority_update_frame_has_no_flags(self):
        f = PriorityUpdateFrame()
        flags = f.parse_flags(0xFF)

        assert not flags
        assert isinstance(flags, Flags)

    def test_priority_update_frame_preserves_unused_flags(self):
        # RFC 9113 Section 4.1: unused flags must be ignored, but the raw
        # flag byte is preserved for callers.
        data = (
            b'\x00\x00\x0A\x10\xFF\x00\x00\x00\x00' +
            b'\x00\x00\x00\x04' +
            b'u=1, i'
        )
        f = decode_frame(data)

        assert isinstance(f, PriorityUpdateFrame)
        assert f.flags == set()
        assert f.flag_byte == 0xFF

    def test_priority_update_frame_serializes_properly(self):
        f = PriorityUpdateFrame(prioritized_stream_id=4, priority_field_value='u=1, i')
        assert f.serialize() == self.payload
        assert f.body_len == 10

        # The reserved bit must be masked off.
        f.prioritized_stream_id = 0x80000004
        assert f.serialize() == self.payload

    def test_priority_update_frame_serializes_empty_field_value(self):
        f = PriorityUpdateFrame(prioritized_stream_id=4)
        assert f.serialize() == (
            b'\x00\x00\x04\x10\x00\x00\x00\x00\x00' +
            b'\x00\x00\x00\x04'
        )

    @pytest.mark.parametrize('prioritized_stream_id', [0, 0x80000000])
    def test_priority_update_frame_rejects_zero_prioritized_stream_id_on_serialize(
        self, prioritized_stream_id
    ):
        f = PriorityUpdateFrame(
            prioritized_stream_id=prioritized_stream_id,
            priority_field_value='u=1',
        )
        with pytest.raises(InvalidDataError):
            f.serialize()

    def test_priority_update_frame_parses_properly(self):
        f = decode_frame(self.payload)

        assert isinstance(f, PriorityUpdateFrame)
        assert f.flags == set()
        assert f.stream_id == 0
        assert f.prioritized_stream_id == 4
        assert f.priority_field_value == 'u=1, i'
        assert f.body_len == 10

    def test_priority_update_frame_parses_empty_field_value(self):
        data = b'\x00\x00\x04\x10\x00\x00\x00\x00\x00\x00\x00\x00\x04'
        f = decode_frame(data)

        assert f.prioritized_stream_id == 4
        assert f.priority_field_value == ''
        assert f.body_len == 4

    def test_priority_update_frame_masks_reserved_bits_on_parse(self):
        data = (
            b'\x00\x00\x0A\x10\x00\x80\x00\x00\x00' +
            b'\x80\x00\x00\x04' +
            b'u=1, i'
        )
        f = decode_frame(data)

        assert f.stream_id == 0
        assert f.prioritized_stream_id == 4
        assert f.priority_field_value == 'u=1, i'

    @pytest.mark.parametrize('priority_field_value', ['u=0', 'u=1, i', 'u=7, i=?1'])
    def test_priority_update_frame_round_trip_priority_field_values(self, priority_field_value):
        f = PriorityUpdateFrame(prioritized_stream_id=8, priority_field_value=priority_field_value)
        decoded = decode_frame(f.serialize())

        assert isinstance(decoded, PriorityUpdateFrame)
        assert decoded.stream_id == 0
        assert decoded.prioritized_stream_id == 8
        assert decoded.priority_field_value == priority_field_value
        assert decoded.body_len == 4 + len(priority_field_value)

    def test_priority_update_frame_reparse_replaces_fields(self):
        f = PriorityUpdateFrame(prioritized_stream_id=4, priority_field_value='u=1')
        f.parse_body(memoryview(b'\x00\x00\x00\x08u=0'))

        assert f.prioritized_stream_id == 8
        assert f.priority_field_value == 'u=0'
        assert f.body_len == 7

    def test_priority_update_frame_never_has_a_stream(self):
        with pytest.raises(InvalidDataError):
            PriorityUpdateFrame(1)

    def test_priority_update_frame_with_nonzero_header_stream_id_fails(self):
        data = (
            b'\x00\x00\x0A\x10\x00\x00\x00\x00\x01' +
            b'\x00\x00\x00\x04' +
            b'u=1, i'
        )
        with pytest.raises(InvalidDataError):
            decode_frame(data)

    @pytest.mark.parametrize('body', [b'', b'\x00', b'\x00\x00', b'\x00\x00\x00'])
    def test_short_priority_update_frame_errors(self, body):
        data = len(body).to_bytes(3, 'big') + b'\x10\x00\x00\x00\x00\x00' + body
        with pytest.raises(InvalidFrameError):
            decode_frame(data)

    @pytest.mark.parametrize('reserved_id', [0x00000000, 0x80000000])
    def test_priority_update_frame_with_zero_prioritized_stream_id_fails(self, reserved_id):
        # RFC 9218 Section 7.1: prioritized stream ID 0 is a PROTOCOL_ERROR.
        data = (
            b'\x00\x00\x04\x10\x00\x00\x00\x00\x00' +
            reserved_id.to_bytes(4, 'big')
        )
        with pytest.raises(InvalidDataError) as excinfo:
            decode_frame(data)
        assert excinfo.value.error_code == 0x1  # PROTOCOL_ERROR

    @pytest.mark.parametrize('invalid_value', [b'\xFF', b'u=1, \x80', b'\x00\xff'])
    def test_priority_update_frame_with_non_ascii_field_fails(self, invalid_value):
        data = (
            (4 + len(invalid_value)).to_bytes(3, 'big') +
            b'\x10\x00\x00\x00\x00\x00' +
            b'\x00\x00\x00\x04' +
            invalid_value
        )
        with pytest.raises(InvalidFrameError):
            decode_frame(data)


class TestExtensionFrame:
    @pytest.mark.parametrize("extra", [0, 1, 16384])
    def test_repr_preview(self, extra):
        frame = ExtensionFrame(255, 1, body=bytes(range(10)) + b"\xff" * extra)
        suffix = "..." if extra else ""
        assert repr(frame).endswith(f"body=<hex:00010203040506070809{suffix}>")

    def test_repr(self):
        f = ExtensionFrame(0xFF, 1, 42, b'hello')
        assert repr(f).endswith("type=255, flag_byte=42, body_len=5, body=<hex:68656c6c6f>")


@pytest.mark.parametrize('body', [b'', b'hello', b'x' * 256])
def test_extension_frame_serialized_body_length(body):
    frame = ExtensionFrame(0xFF, 1, 42, body)
    decoded = decode_frame(frame.serialize())
    assert decoded.body == body
    assert decoded.body_len == len(body)
    assert decoded.flag_byte == 42
    frame.body = b'replacement'
    decoded = decode_frame(frame.serialize())
    assert decoded.body == b'replacement'
    assert decoded.body_len == len(frame.body)
