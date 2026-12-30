"""
Framing logic for HTTP/2.

Provides both classes to represent framed
data and logic for aiding the connection when it comes to reading from the
socket.
"""
from __future__ import annotations

import binascii
import struct
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterable  # pragma: no cover

from .exceptions import InvalidDataError, InvalidFrameError, InvalidPaddingError, UnknownFrameError
from .flags import Flag, Flags

FRAME_MAX_LEN = (2 ** 14)
"""The maximum initial length of a frame. Some frames have shorter maximum lengths."""

FRAME_MAX_ALLOWED_LEN = (2 ** 24) - 1
"""The maximum allowed length of a frame."""

# Stream association enumerations.
_STREAM_ASSOC_HAS_STREAM = "has-stream"
_STREAM_ASSOC_NO_STREAM = "no-stream"
_STREAM_ASSOC_EITHER = "either"

# Structs for packing and unpacking

_STRUCT_HBBBL = struct.Struct(">HBBBL")
"""16-bit unsigned integer + 3x 8-bit unsigned integer + 32-bit unsigned integer"""

_STRUCT_LL = struct.Struct(">LL")
"""32-bit unsigned integer + 32-bit unsigned integer"""

_STRUCT_HL = struct.Struct(">HL")
"""16-bit unsigned integer + 32-bit unsigned integer"""

_STRUCT_LB = struct.Struct(">LB")
"""32-bit unsigned integer + 8-bit unsigned integer"""

_STRUCT_L = struct.Struct(">L")
"""32-bit unsigned integer"""

_STRUCT_H = struct.Struct(">H")
"""16-bit unsigned integer"""

_STRUCT_B = struct.Struct(">B")
"""1-byte"""


class Frame:
    """
    The base class for all HTTP/2 frames.
    """

    #: The flags defined on this type of frame.
    defined_flags: list[Flag] = []

    #: The byte used to define the type of the frame.
    type: int | None = None

    # If 'has-stream', the frame's stream_id must be non-zero. If 'no-stream',
    # it must be zero. If 'either', it's not checked.
    stream_association: str | None = None

    def __init__(self, stream_id: int, flags: Iterable[str] = ()) -> None:
        #: The stream identifier for the stream this frame was received on.
        #: Set to 0 for frames sent on the connection (stream-id 0).
        self.stream_id = stream_id

        #: The flags set for this frame.
        self.flags = Flags(self.defined_flags)

        #: The frame length, excluding the nine-byte header.
        self.body_len = 0

        #: The raw flag byte from the frame header, including undefined flags.
        self.flag_byte = 0

        for flag in flags:
            self.flags.add(flag)

        if not self.stream_id and self.stream_association == _STREAM_ASSOC_HAS_STREAM:
            msg = f"Stream ID must be non-zero for {type(self).__name__}"
            raise InvalidDataError(msg)
        if self.stream_id and self.stream_association == _STREAM_ASSOC_NO_STREAM:
            msg = f"Stream ID must be zero for {type(self).__name__} with stream_id={self.stream_id}"
            raise InvalidDataError(msg)

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(stream_id={self.stream_id}, flags={self.flags!r}): {self._body_repr()}"
        )

    def _body_repr(self) -> str:
        # More specific implementation may be provided by subclasses of Frame.
        # This fallback shows the serialized (and truncated) body content.
        return _raw_data_repr(self.serialize_body())

    @staticmethod
    def explain(data: memoryview) -> tuple[Frame, int]:
        """
        Takes a bytestring and tries to parse a single frame and print it.

        This function is only provided for debugging purposes.

        :param data: A memoryview object containing the raw data of at least
                     one complete frame (header and body).

        .. versionadded:: 6.0.0
        """
        frame, length = Frame.parse_frame_header(data[:9])
        frame.parse_body(data[9:9 + length])
        print(frame)  # noqa: T201
        return frame, length

    @staticmethod
    def parse_frame_header(header: memoryview, strict: bool = False) -> tuple[Frame, int]:
        """
        Takes a 9-byte frame header and returns a tuple of the appropriate
        Frame object and the length that needs to be read from the socket.

        This populates the flags field, and determines how long the body is.

        :param header: A memoryview object containing the 9-byte frame header
                       data of a frame. Must not contain more or less.

        :param strict: Whether to raise an exception when encountering a frame
            not defined by spec and implemented by hyperframe.

        :raises hyperframe.exceptions.UnknownFrameError: If a frame of unknown
            type is received.

        .. versionchanged:: 5.0.0
            Added ``strict`` parameter to accommodate :class:`ExtensionFrame`
        """
        try:
            length_high, length_low, typ_e, flags, stream_id = _STRUCT_HBBBL.unpack(header)
        except struct.error as err:
            msg = "Invalid frame header"
            raise InvalidFrameError(msg) from err

        # First 24 bits are frame length.
        length = (length_high << 8) + length_low
        stream_id &= 0x7FFFFFFF # mask off the reserved bit, RFC 9113, Section 4.1

        try:
            frame = FRAMES[typ_e](stream_id)
        except KeyError as err:
            if strict:
                raise UnknownFrameError(typ_e, length) from err
            frame = ExtensionFrame(type=typ_e, stream_id=stream_id)

        frame.parse_flags(flags)
        return (frame, length)

    def parse_flags(self, flag_byte: int) -> Flags:
        self.flag_byte = flag_byte
        self.flags = Flags(self.defined_flags)
        for flag, flag_bit in self.defined_flags:
            if flag_byte & flag_bit:
                self.flags.add(flag)

        return self.flags

    def serialize(self, max_size: int = FRAME_MAX_ALLOWED_LEN) -> bytes:
        """
        Serialize the frame, optionally limiting its body to the peer's
        negotiated maximum size. The 24-bit wire limit always applies.
        """
        body = self.serialize_body()
        flags = 0
        for flag, flag_bit in self.defined_flags:
            if flag in self.flags:
                flags |= flag_bit
        return self._serialize(body, flags, max_size)

    def _serialize(self, body: bytes, flags: int, max_size: int) -> bytes:
        self.body_len = len(body)
        limit = min(max_size, FRAME_MAX_ALLOWED_LEN)
        if self.body_len > limit:
            msg = f"Frame body exceeds maximum allowed length: {self.body_len} > {limit}"
            raise InvalidFrameError(msg)

        header = _STRUCT_HBBBL.pack(
            (self.body_len >> 8) & 0xFFFF,  # Length spread over top 24 bits
            self.body_len & 0xFF,
            self.type,
            flags,
            self.stream_id & 0x7FFFFFFF,  # mask off the reserved bit, RFC 9113, Section 4.1
        )

        return header + body

    def serialize_body(self) -> bytes:
        raise NotImplementedError

    def parse_body(self, data: memoryview) -> None:
        """
        Given the body of a frame, parses it into frame data. This populates
        the non-header parts of the frame: that is, it does not populate the
        stream ID or flags.

        :param data: A memoryview object containing the body data of the frame.
                     Must not contain *more* data than the length returned by
                     :meth:`parse_frame_header
                     <hyperframe.frame.Frame.parse_frame_header>`.
        """
        raise NotImplementedError


class Padding:
    """
    Mixin for frames that contain padding. Defines extra fields that can be
    used and set by frames that can be padded.
    """

    def __init__(self, stream_id: int, pad_length: int = 0, **kwargs: Any) -> None:
        super().__init__(stream_id, **kwargs)  # type: ignore

        #: The length of the padding to use.
        self.pad_length = pad_length

    def serialize_padding_data(self) -> bytes:
        if "PADDED" in self.flags:  # type: ignore
            if not 0 <= self.pad_length <= 0xFF:
                msg = f"Invalid padding length: {self.pad_length}"
                raise InvalidDataError(msg)
            return _STRUCT_B.pack(self.pad_length)
        return b""

    def parse_padding_data(self, data: memoryview) -> int:
        self.pad_length = 0
        if "PADDED" in self.flags:  # type: ignore
            try:
                self.pad_length = _STRUCT_B.unpack_from(data)[0]
            except struct.error as err:
                msg = "Invalid Padding data"
                raise InvalidFrameError(msg) from err
            return 1
        return 0

    #: .. deprecated:: 5.2.1
    #:    Use self.pad_length instead.
    @property
    def total_padding(self) -> int:  # pragma: no cover
        import warnings  # noqa: PLC0415
        warnings.warn(
            "total_padding contains the same information as pad_length.",
            DeprecationWarning,
            stacklevel=2,
        )
        return self.pad_length


class Priority:
    """
    Mixin for frames that contain priority data. Defines extra fields that can
    be used and set by frames that contain priority data.
    """

    def __init__(self,
                 stream_id: int,
                 depends_on: int = 0x0,
                 stream_weight: int = 0x0,
                 exclusive: bool = False,
                 **kwargs: Any) -> None:
        super().__init__(stream_id, **kwargs)  # type: ignore

        #: The stream ID of the stream on which this stream depends.
        self.depends_on = depends_on

        #: The weight of the stream. This is an integer between 0 and 256.
        self.stream_weight = stream_weight

        #: Whether the exclusive bit was set.
        self.exclusive = exclusive

    def serialize_priority_data(self) -> bytes:
        if not 0 <= self.stream_weight <= 0xFF:
            msg = f"Invalid priority stream weight: {self.stream_weight}"
            raise InvalidDataError(msg)
        masked_depends_on = self.depends_on & 0x7FFFFFFF  # mask off the exclusive bit, RFC 9113, Section 6.3
        exclusive = 0x80000000 if self.exclusive else 0
        return _STRUCT_LB.pack(
            masked_depends_on | exclusive,
            self.stream_weight,
        )

    def parse_priority_data(self, data: memoryview) -> int:
        try:
            self.depends_on, self.stream_weight = _STRUCT_LB.unpack_from(data)
        except struct.error as err:
            msg = "Invalid Priority data"
            raise InvalidFrameError(msg) from err

        self.exclusive = bool(self.depends_on >> 31)
        self.depends_on &= 0x7FFFFFFF  # mask off the exclusive bit, RFC 9113, Section 6.3
        return _STRUCT_LB.size


class DataFrame(Padding, Frame):
    """
    DATA frames convey arbitrary, variable-length sequences of octets
    associated with a stream. One or more DATA frames are used, for instance,
    to carry HTTP request or response payloads.
    """

    #: The flags defined for DATA frames.
    defined_flags = [
        Flag("END_STREAM", 0x01),
        Flag("PADDED", 0x08),
    ]

    #: The type byte for data frames.
    type = 0x0

    stream_association = _STREAM_ASSOC_HAS_STREAM

    def __init__(self, stream_id: int, data: bytes = b"", **kwargs: Any) -> None:
        super().__init__(stream_id, **kwargs)

        #: The data contained in this frame.
        self.data = data

    def serialize_body(self) -> bytes:
        padding_data = self.serialize_padding_data()
        if isinstance(self.data, memoryview):
            self.data = self.data.tobytes()

        if not padding_data:
            if type(self.data) is bytes:
                return self.data

            # Join the buffer so the frame header uses its actual length.
            return b"".join((self.data,))

        padding = b"\0" * self.pad_length
        return b"".join((padding_data, self.data, padding))

    def parse_body(self, data: memoryview) -> None:
        self.body_len = len(data)

        padding_data_length = self.parse_padding_data(data)
        if padding_data_length:
            data = data[padding_data_length:]

        if self.pad_length:
            if len(data) < self.pad_length:
                msg = "Padding is too long."
                raise InvalidPaddingError(msg)
            data = data[:len(data)-self.pad_length]

        self.data = data.tobytes()


    @property
    def flow_controlled_length(self) -> int:
        """
        The length of the frame that needs to be accounted for when considering
        flow control.
        """
        padding_len = 0
        if "PADDED" in self.flags:
            # Account for extra 1-byte padding length field, which is still
            # present if possibly zero-valued.
            padding_len = self.pad_length + 1
        return len(self.data) + padding_len


class PriorityFrame(Priority, Frame):
    """
    The PRIORITY frame specifies the sender-advised priority of a stream. It
    can be sent at any time for an existing stream. This enables
    reprioritisation of existing streams.
    """

    #: The type byte defined for PRIORITY frames.
    type = 0x02

    stream_association = _STREAM_ASSOC_HAS_STREAM

    def _body_repr(self) -> str:
        return f"exclusive={self.exclusive}, depends_on={self.depends_on}, stream_weight={self.stream_weight}"

    def serialize_body(self) -> bytes:
        return self.serialize_priority_data()

    def parse_body(self, data: memoryview) -> None:
        if len(data) > _STRUCT_LB.size:
            msg = f"PRIORITY must have {_STRUCT_LB.size} byte body: actual length {len(data)}."
            raise InvalidFrameError(msg)

        self.parse_priority_data(data)
        self.body_len = _STRUCT_LB.size


class RstStreamFrame(Frame):
    """
    The RST_STREAM frame allows for abnormal termination of a stream. When sent
    by the initiator of a stream, it indicates that they wish to cancel the
    stream or that an error condition has occurred. When sent by the receiver
    of a stream, it indicates that either the receiver is rejecting the stream,
    requesting that the stream be cancelled or that an error condition has
    occurred.
    """

    #: The flags defined for RST_STREAM frames.
    defined_flags: list[Flag] = []

    #: The type byte defined for RST_STREAM frames.
    type = 0x03

    stream_association = _STREAM_ASSOC_HAS_STREAM

    def __init__(self, stream_id: int, error_code: int = 0, **kwargs: Any) -> None:
        super().__init__(stream_id, **kwargs)

        #: The error code used when resetting the stream.
        self.error_code = error_code

    def _body_repr(self) -> str:
        return f"error_code={self.error_code}"

    def serialize_body(self) -> bytes:
        return _STRUCT_L.pack(self.error_code)

    def parse_body(self, data: memoryview) -> None:
        if len(data) != _STRUCT_L.size:
            msg = f"RST_STREAM must have {_STRUCT_L.size} byte body: actual length {len(data)}."
            raise InvalidFrameError(msg)
        self.body_len = _STRUCT_L.size

        try:
            self.error_code = _STRUCT_L.unpack(data)[0]
        except struct.error as err:  # pragma: no cover
            msg = "Invalid RST_STREAM body"
            raise InvalidFrameError(msg) from err



class SettingsFrame(Frame):
    """
    The SETTINGS frame conveys configuration parameters that affect how
    endpoints communicate. The parameters are either constraints on peer
    behavior or preferences.

    Settings are not negotiated. Settings describe characteristics of the
    sending peer, which are used by the receiving peer. Different values for
    the same setting can be advertised by each peer. For example, a client
    might set a high initial flow control window, whereas a server might set a
    lower value to conserve resources.
    """

    #: The flags defined for SETTINGS frames.
    defined_flags = [Flag("ACK", 0x01)]

    #: The type byte defined for SETTINGS frames.
    type = 0x04

    stream_association = _STREAM_ASSOC_NO_STREAM

    # We need to define the known settings, they may as well be class attributes.
    #: The byte that signals the SETTINGS_HEADER_TABLE_SIZE setting.
    HEADER_TABLE_SIZE = 0x01
    #: The byte that signals the SETTINGS_ENABLE_PUSH setting.
    ENABLE_PUSH = 0x02
    #: The byte that signals the SETTINGS_MAX_CONCURRENT_STREAMS setting.
    MAX_CONCURRENT_STREAMS = 0x03
    #: The byte that signals the SETTINGS_INITIAL_WINDOW_SIZE setting.
    INITIAL_WINDOW_SIZE = 0x04
    #: The byte that signals the SETTINGS_MAX_FRAME_SIZE setting.
    MAX_FRAME_SIZE = 0x05
    #: The byte that signals the SETTINGS_MAX_HEADER_LIST_SIZE setting.
    MAX_HEADER_LIST_SIZE = 0x06
    #: The byte that signals SETTINGS_ENABLE_CONNECT_PROTOCOL setting.
    ENABLE_CONNECT_PROTOCOL = 0x08
    #: The byte that signals the SETTINGS_NO_RFC7540_PRIORITIES setting. See https://datatracker.ietf.org/doc/html/rfc9218#name-disabling-rfc-7540-stream-p
    NO_RFC7540_PRIORITIES = 0x09

    def __init__(self, stream_id: int = 0, settings: dict[int, int] | None = None, **kwargs: Any) -> None:
        super().__init__(stream_id, **kwargs)

        #: A dictionary of the setting type byte to the value of the setting.
        self.settings: dict[int, int] = settings or {}
        self._validate_ack()

    def _validate_ack(self) -> None:
        if self.settings and "ACK" in self.flags:
            msg = "Settings must be empty if ACK flag is set."
            raise InvalidDataError(msg)

    def _body_repr(self) -> str:
        return f"settings={self.settings}"

    def serialize_body(self) -> bytes:
        self._validate_ack()
        entries = []
        for setting_identifier, setting_value in self.settings.items():
            # RFC 9113 Section 6.5.1: apply the existing field masks before validation.
            identifier = setting_identifier & 0xFFFF
            value = setting_value & 0xFFFFFFFF
            self._validate_setting(identifier, value)
            entries.append(_STRUCT_HL.pack(identifier, value))
        return b"".join(entries)

    def parse_body(self, data: memoryview) -> None:
        self.settings = {}

        if "ACK" in self.flags and len(data) > 0:
            msg = f"SETTINGS ack frame must not have payload: got {len(data)} bytes"
            raise InvalidDataError(msg)

        body_len = 0
        for i in range(0, len(data), 6):
            try:
                name, value = _STRUCT_HL.unpack_from(data, i)
            except struct.error as err:
                msg = "Invalid SETTINGS body"
                raise InvalidFrameError(msg) from err

            self.settings[name] = value
            body_len += 6

        # RFC 9113 Section 6.5.2 bounds the values of known settings.
        # Duplicate identifiers collapse above (last value wins), so
        # validate the resulting settings.
        for setting_identifier, setting_value in self.settings.items():
            self._validate_setting(setting_identifier, setting_value)

        self.body_len = body_len

    def _validate_setting(self, identifier: int, value: int) -> None:
        if identifier == self.ENABLE_PUSH and value not in (0, 1):
            msg = f"Invalid SETTINGS_ENABLE_PUSH value: {value}"
            raise InvalidDataError(msg)
        if identifier == self.INITIAL_WINDOW_SIZE and value > 0x7FFFFFFF:
            msg = f"Invalid SETTINGS_INITIAL_WINDOW_SIZE value: {value}"
            raise InvalidDataError(msg, error_code=0x3)  # FLOW_CONTROL_ERROR
        if identifier == self.MAX_FRAME_SIZE and not 16384 <= value <= 16777215:
            msg = f"Invalid SETTINGS_MAX_FRAME_SIZE value: {value}"
            raise InvalidDataError(msg)
        if identifier == self.ENABLE_CONNECT_PROTOCOL and value not in (0, 1):
            msg = f"Invalid SETTINGS_ENABLE_CONNECT_PROTOCOL value: {value}"
            raise InvalidDataError(msg)
        if identifier == self.NO_RFC7540_PRIORITIES and value not in (0, 1):
            msg = f"Invalid SETTINGS_NO_RFC7540_PRIORITIES value: {value}"
            raise InvalidDataError(msg)


class PushPromiseFrame(Padding, Frame):
    """
    The PUSH_PROMISE frame is used to notify the peer endpoint in advance of
    streams the sender intends to initiate.
    """

    #: The flags defined for PUSH_PROMISE frames.
    defined_flags = [
        Flag("END_HEADERS", 0x04),
        Flag("PADDED", 0x08),
    ]

    #: The type byte defined for PUSH_PROMISE frames.
    type = 0x05

    stream_association = _STREAM_ASSOC_HAS_STREAM

    def __init__(self, stream_id: int, promised_stream_id: int = 0, data: bytes = b"", **kwargs: Any) -> None:
        super().__init__(stream_id, **kwargs)

        #: The stream ID that is promised by this frame.
        self.promised_stream_id = promised_stream_id

        #: The HPACK-encoded header block for the simulated request on the new
        #: stream.
        self.data = data

    def _body_repr(self) -> str:
        return f"promised_stream_id={self.promised_stream_id}, data={_raw_data_repr(self.data)}"

    def serialize_body(self) -> bytes:
        padding_data = self.serialize_padding_data()
        data = _STRUCT_L.pack(self.promised_stream_id & 0x7FFFFFFF) # mask off the reserved bit, RFC 9113, Section 6.6

        if not padding_data:
            return b"".join((data, self.data))

        padding = b"\0" * self.pad_length
        return b"".join((padding_data, data, self.data, padding))

    def parse_body(self, data: memoryview) -> None:
        # body:
        # 1-byte padding length (if PADDED flag set)
        # 4-byte promised stream ID masked with reserved bit
        # n-bytes header block fragment
        # n-bytes padding (if PADDED flag set)

        padding_data_length = self.parse_padding_data(data)

        try:
            self.promised_stream_id = _STRUCT_L.unpack_from(data, padding_data_length)[0]
        except struct.error as err:
            msg = "Invalid PUSH_PROMISE body"
            raise InvalidFrameError(msg) from err

        # mask off the reserved bit, RFC 9113, Section 6.6
        self.promised_stream_id &= 0x7FFFFFFF

        if self.promised_stream_id == 0 or self.promised_stream_id % 2 != 0:
            msg = f"Invalid PUSH_PROMISE promised stream id: {self.promised_stream_id}"
            raise InvalidDataError(msg)

        if self.promised_stream_id == self.stream_id:
            # The promised stream must be idle; the associated stream
            # already exists, so it cannot be promised (RFC 9113,
            # Sections 5.1.1 and 6.6).
            msg = f"Invalid PUSH_PROMISE promised stream id: {self.promised_stream_id}"
            raise InvalidDataError(msg)

        if self.pad_length:
            padded_data_length = len(data) - padding_data_length - _STRUCT_L.size
            if padded_data_length < self.pad_length:
                msg = "Padding is too long."
                raise InvalidPaddingError(msg)

        self.data = data[padding_data_length+_STRUCT_L.size:len(data)-self.pad_length].tobytes()
        self.body_len = len(data)


class PingFrame(Frame):
    """
    The PING frame is a mechanism for measuring a minimal round-trip time from
    the sender, as well as determining whether an idle connection is still
    functional. PING frames can be sent from any endpoint.
    """

    #: The flags defined for PING frames.
    defined_flags = [Flag("ACK", 0x01)]

    #: The type byte defined for PING frames.
    type = 0x06

    stream_association = _STREAM_ASSOC_NO_STREAM

    BODY_SIZE = 8

    def __init__(self, stream_id: int = 0, opaque_data: bytes = b"", **kwargs: Any) -> None:
        super().__init__(stream_id, **kwargs)

        #: The opaque data sent in this PING frame, as a bytestring.
        self.opaque_data = opaque_data

    def _body_repr(self) -> str:
        return f"opaque_data={self.opaque_data!r}"

    def serialize_body(self) -> bytes:
        if len(self.opaque_data) > self.BODY_SIZE:
            msg = f"PING frame may not have more than {self.BODY_SIZE} bytes of data, got {len(self.opaque_data)}"
            raise InvalidFrameError(msg)

        data = self.opaque_data
        data += b"\x00" * (self.BODY_SIZE - len(self.opaque_data))
        return data

    def parse_body(self, data: memoryview) -> None:
        if len(data) != self.BODY_SIZE:
            msg = f"PING frame must have {self.BODY_SIZE} byte length: got {len(data)}"
            raise InvalidFrameError(msg)
        self.body_len = self.BODY_SIZE
        self.opaque_data = data.tobytes()


class GoAwayFrame(Frame):
    """
    The GOAWAY frame informs the remote peer to stop creating streams on this
    connection. It can be sent from the client or the server. Once sent, the
    sender will ignore frames sent on new streams for the remainder of the
    connection.
    """

    #: The flags defined for GOAWAY frames.
    defined_flags: list[Flag] = []

    #: The type byte defined for GOAWAY frames.
    type = 0x07

    stream_association = _STREAM_ASSOC_NO_STREAM

    def __init__(self,
                 stream_id: int = 0,
                 last_stream_id: int = 0,
                 error_code: int = 0,
                 additional_data: bytes = b"",
                 **kwargs: Any) -> None:
        super().__init__(stream_id, **kwargs)

        #: The last stream ID definitely seen by the remote peer.
        self.last_stream_id = last_stream_id

        #: The error code for connection teardown.
        self.error_code = error_code

        #: Any additional data sent in the GOAWAY.
        self.additional_data = additional_data

    def _body_repr(self) -> str:
        return f"last_stream_id={self.last_stream_id}, error_code={self.error_code}, additional_data={self.additional_data!r}"

    def serialize_body(self) -> bytes:
        data = _STRUCT_LL.pack(
            self.last_stream_id & 0x7FFFFFFF, # mask off the reserved bit, RFC 9113, Section 6.8
            self.error_code,
        )
        data += self.additional_data

        return data

    def parse_body(self, data: memoryview) -> None:
        try:
            self.last_stream_id, self.error_code = _STRUCT_LL.unpack_from(data)
        except struct.error as err:
            msg = "Invalid GOAWAY body."
            raise InvalidFrameError(msg) from err

        # mask off the reserved bit, RFC 9113, Section 6.8
        self.last_stream_id = self.last_stream_id & 0x7FFFFFFF
        self.body_len = len(data)
        self.additional_data = data[8:].tobytes()


class WindowUpdateFrame(Frame):
    """
    The WINDOW_UPDATE frame is used to implement flow control.

    Flow control operates at two levels: on each individual stream and on the
    entire connection.

    Both types of flow control are hop by hop; that is, only between the two
    endpoints. Intermediaries do not forward WINDOW_UPDATE frames between
    dependent connections. However, throttling of data transfer by any receiver
    can indirectly cause the propagation of flow control information toward the
    original sender.
    """

    #: The flags defined for WINDOW_UPDATE frames.
    defined_flags: list[Flag] = []

    #: The type byte defined for WINDOW_UPDATE frames.
    type = 0x08

    stream_association = _STREAM_ASSOC_EITHER

    BODY_SIZE = 4

    def __init__(self, stream_id: int, window_increment: int = 0, **kwargs: Any) -> None:
        super().__init__(stream_id, **kwargs)

        #: The amount the flow control window is to be incremented.
        self.window_increment = window_increment

    def _body_repr(self) -> str:
        return f"window_increment={self.window_increment}"

    def _validate_data(self) -> None:
        # RFC 9113 Section 6.9: the increment is 31 bits and 0 is a
        # PROTOCOL_ERROR. Reject rather than mask, which would silently
        # change the requested increment.
        if not 1 <= self.window_increment <= 2**31 - 1:
            msg = "WINDOW_UPDATE increment must be between 1 to 2^31-1"
            raise InvalidDataError(msg)

    def serialize_body(self) -> bytes:
        self._validate_data()
        return _STRUCT_L.pack(self.window_increment)

    def parse_body(self, data: memoryview) -> None:
        if len(data) > self.BODY_SIZE:
            msg = f"WINDOW_UPDATE frame must have {self.BODY_SIZE} byte length: got {len(data)}"
            raise InvalidFrameError(msg)
        self.body_len = self.BODY_SIZE

        try:
            self.window_increment = _STRUCT_L.unpack(data)[0]
        except struct.error as err:
            msg = "Invalid WINDOW_UPDATE body"
            raise InvalidFrameError(msg) from err

        # mask off the reserved bit, RFC 9113, Section 6.9
        self.window_increment = self.window_increment & 0x7FFFFFFF

        self._validate_data()


class HeadersFrame(Padding, Priority, Frame):
    """
    The HEADERS frame carries name-value pairs. It is used to open a stream.
    HEADERS frames can be sent on a stream in the "open" or "half closed
    (remote)" states.

    The HeadersFrame class is actually basically a data frame in this
    implementation, because of the requirement to control the sizes of frames.
    A header block fragment that doesn't fit in an entire HEADERS frame needs
    to be followed with CONTINUATION frames. From the perspective of the frame
    building code the header block is an opaque data segment.
    """

    #: The flags defined for HEADERS frames.
    defined_flags = [
        Flag("END_STREAM", 0x01),
        Flag("END_HEADERS", 0x04),
        Flag("PADDED", 0x08),
        Flag("PRIORITY", 0x20),
    ]

    #: The type byte defined for HEADERS frames.
    type = 0x01

    stream_association = _STREAM_ASSOC_HAS_STREAM

    def __init__(self, stream_id: int, data: bytes = b"", **kwargs: Any) -> None:
        super().__init__(stream_id, **kwargs)

        #: The HPACK-encoded header block.
        self.data = data

    def _body_repr(self) -> str:
        return f"exclusive={self.exclusive}, depends_on={self.depends_on}, stream_weight={self.stream_weight}, data={_raw_data_repr(self.data)}"

    def serialize_body(self) -> bytes:
        padding_data = self.serialize_padding_data()

        if "PRIORITY" in self.flags:
            priority_data = self.serialize_priority_data()
        else:
            priority_data = b""

        if not padding_data:
            if not priority_data and type(self.data) is bytes:
                return self.data

            return b"".join((priority_data, self.data))

        padding = b"\0" * self.pad_length
        return b"".join((padding_data, priority_data, self.data, padding))

    def parse_body(self, data: memoryview) -> None:
        # body:
        # 1-byte padding length (if PADDED flag set)
        # 5-byte priority data (if PRIORITY flag set)
        # n-bytes header block fragment
        # n-bytes padding (if PADDED flag set)

        self.body_len = len(data)

        padding_data_length = self.parse_padding_data(data)
        if padding_data_length:
            data = data[padding_data_length:]

        if "PRIORITY" in self.flags:
            priority_data_length = self.parse_priority_data(data)
            data = data[priority_data_length:]
        else:
            self.depends_on = 0
            self.stream_weight = 0
            self.exclusive = False

        if self.pad_length:
            if len(data) < self.pad_length:
                msg = "Padding is too long."
                raise InvalidPaddingError(msg)
            data = data[:len(data)-self.pad_length]

        self.data = data.tobytes()


class ContinuationFrame(Frame):
    """
    The CONTINUATION frame is used to continue a sequence of header block
    fragments. Any number of CONTINUATION frames can be sent on an existing
    stream, as long as the preceding frame on the same stream is one of
    HEADERS, PUSH_PROMISE or CONTINUATION without the END_HEADERS flag set.

    Much like the HEADERS frame, hyper treats this as an opaque data frame with
    different flags and a different type.
    """

    #: The flags defined for CONTINUATION frames.
    defined_flags = [Flag("END_HEADERS", 0x04)]

    #: The type byte defined for CONTINUATION frames.
    type = 0x09

    stream_association = _STREAM_ASSOC_HAS_STREAM

    def __init__(self, stream_id: int, data: bytes = b"", **kwargs: Any) -> None:
        super().__init__(stream_id, **kwargs)

        #: The HPACK-encoded header block.
        self.data = data

    def _body_repr(self) -> str:
        return f"data={_raw_data_repr(self.data)}"

    def serialize_body(self) -> bytes:
        return self.data

    def parse_body(self, data: memoryview) -> None:
        self.data = data.tobytes()
        self.body_len = len(data)


class AltSvcFrame(Frame):
    """
    The ALTSVC frame is used to advertise alternate services that the current
    host, or a different one, can understand. This frame is standardised as
    part of RFC 7838.

    This frame does no work to validate that the ALTSVC field parameter is
    acceptable per the rules of RFC 7838.

    .. note:: If the ``stream_id`` of this frame is nonzero, the origin field
              must have zero length. Conversely, if the ``stream_id`` of this
              frame is zero, the origin field must have nonzero length. Put
              another way, a valid ALTSVC frame has ``stream_id != 0`` XOR
              ``len(origin) != 0``.
    """

    type = 0x0A

    stream_association = _STREAM_ASSOC_EITHER

    def __init__(self, stream_id: int, origin: bytes = b"", field: bytes = b"", **kwargs: Any) -> None:
        super().__init__(stream_id, **kwargs)

        if not isinstance(origin, bytes):
            msg = "AltSvc origin must be a bytestring."
            raise InvalidDataError(msg)
        if not isinstance(field, bytes):
            msg = "AltSvc field must be a bytestring."
            raise InvalidDataError(msg)
        self.origin = origin
        self.field = field

    def _body_repr(self) -> str:
        return f"origin={self.origin!r}, field={self.field!r}"

    def serialize_body(self) -> bytes:
        origin_len = _STRUCT_H.pack(len(self.origin))
        return b"".join([origin_len, self.origin, self.field])

    def parse_body(self, data: memoryview) -> None:
        try:
            origin_len = _STRUCT_H.unpack_from(data)[0]
            self.origin = data[2:2+origin_len].tobytes()

            if len(self.origin) != origin_len:
                msg = "Invalid ALTSVC frame body."
                raise InvalidFrameError(msg)

            self.field = data[2+origin_len:].tobytes()
        except (struct.error, ValueError) as err:
            msg = "Invalid ALTSVC frame body."
            raise InvalidFrameError(msg) from err

        if (self.stream_id == 0) == (len(self.origin) == 0):
            msg = "Invalid ALTSVC frame body - origin and stream ID are mutually exclusive."
            raise InvalidDataError(msg)

        self.body_len = len(data)


class OriginFrame(Frame):
    """
    RFC 8336: The ORIGIN HTTP/2 Frame
    https://datatracker.ietf.org/doc/html/rfc8336
    """

    type = 0x0C

    stream_association = _STREAM_ASSOC_NO_STREAM

    #: Flags reserved for backwards-incompatible changes (RFC 8336, Section 2.2).
    RESERVED_FLAGS = 0x0F

    def __init__(self, stream_id: int = 0, origin_entries: list[str] | None = None, **kwargs: Any) -> None:
        super().__init__(stream_id, **kwargs)

        #: The list of origin entries (as ASCII strings) contained in this frame.
        self.origin_entries: list[str] = origin_entries or []

    def _body_repr(self) -> str:
        return f"origin_entries={self.origin_entries!r}"

    def serialize_body(self) -> bytes:
        return b"".join([_STRUCT_H.pack(len(origin)) + origin.encode("ascii") for origin in self.origin_entries])

    def parse_body(self, data: memoryview) -> None:
        self.origin_entries = []
        offset = 0
        while offset < len(data):
            if offset + _STRUCT_H.size > len(data):
                msg = f"Invalid ORIGIN frame body - invalid origin length at offset {offset}."
                raise InvalidFrameError(msg)

            origin_len = _STRUCT_H.unpack_from(data, offset)[0]
            offset += _STRUCT_H.size
            origin_end = offset + origin_len
            if origin_end > len(data):
                msg = f"Invalid ORIGIN frame body - invalid origin at offset {offset}."
                raise InvalidFrameError(msg)

            raw_origin = data[offset:origin_end].tobytes()
            offset = origin_end

            if not raw_origin.isascii():
                continue

            self.origin_entries.append(raw_origin.decode("ascii"))

        self.body_len = len(data)


class PriorityUpdateFrame(Frame):
    """
    RFC 9218: Extensible Prioritization Scheme for HTTP
    https://datatracker.ietf.org/doc/html/rfc9218
    """

    type = 0x10

    stream_association = _STREAM_ASSOC_NO_STREAM

    def __init__(self, stream_id: int = 0, prioritized_stream_id: int = 0, priority_field_value: str = "", **kwargs: Any) -> None:
        super().__init__(stream_id, **kwargs)

        #: The stream identifier for the stream that is the target of the priority update.
        self.prioritized_stream_id = prioritized_stream_id

        #: The priority update value in ASCII text, encoded using Structured Fields.
        #: This is the same representation as the Priority header field value.
        self.priority_field_value = priority_field_value

    def _body_repr(self) -> str:
        return f"stream_id={self.stream_id}, prioritized_stream_id={self.prioritized_stream_id}, priority_field_value={self.priority_field_value}"

    def serialize_body(self) -> bytes:
        prioritized_stream_id = self.prioritized_stream_id & 0x7FFFFFFF  # mask off the reserved bit, RFC 9218, Section 7.1
        if prioritized_stream_id == 0:
            msg = "Invalid PRIORITY_UPDATE frame body - prioritized stream ID must be non-zero."
            raise InvalidDataError(msg)
        body = _STRUCT_L.pack(prioritized_stream_id)
        body += self.priority_field_value.encode("ascii")
        return body

    def parse_body(self, data: memoryview) -> None:
        try:
            self.prioritized_stream_id = _STRUCT_L.unpack_from(data)[0]
        except struct.error as err:
            msg = "Invalid PRIORITY_UPDATE frame body."
            raise InvalidFrameError(msg) from err

        # mask off the reserved bit, RFC 9218, Section 7.1
        self.prioritized_stream_id &= 0x7FFFFFFF
        if self.prioritized_stream_id == 0:
            msg = "Invalid PRIORITY_UPDATE frame body - prioritized stream ID must be non-zero."
            raise InvalidDataError(msg)

        priority_field_value = data[_STRUCT_L.size:].tobytes()
        if not priority_field_value.isascii():
            msg = "Invalid PRIORITY_UPDATE frame body - invalid priority field value."
            raise InvalidFrameError(msg)
        self.priority_field_value = priority_field_value.decode("ascii")

        self.body_len = len(data)


class ExtensionFrame(Frame):
    """
    ExtensionFrame is used to wrap frames which are not natively interpretable
    by hyperframe.

    Although certain byte prefixes are ordained by specification to have
    certain contextual meanings, frames with other prefixes are not prohibited,
    and may be used to communicate arbitrary meaning between HTTP/2 peers.

    Thus, hyperframe, rather than raising an exception when such a frame is
    encountered, wraps it in a generic frame to be properly acted upon by
    upstream consumers which might have additional context on how to use it.

    .. versionadded:: 5.0.0
    """

    stream_association = _STREAM_ASSOC_EITHER

    def __init__(self, type: int, stream_id: int, flag_byte: int = 0x0, body: bytes = b"", **kwargs: Any) -> None:  # noqa: A002
        super().__init__(stream_id, **kwargs)
        self.type = type
        self.flag_byte = flag_byte
        self.body = body
        self.body_len = len(body)

    def _body_repr(self) -> str:
        return f"type={self.type}, flag_byte={self.flag_byte}, body_len={self.body_len}, body={_raw_data_repr(self.body)}"

    def parse_flags(self, flag_byte: int) -> None:  # type: ignore
        """
        For extension frames, we parse the flags by just storing a flag byte.
        """
        self.flag_byte = flag_byte

    def parse_body(self, data: memoryview) -> None:
        self.body = data.tobytes()
        self.body_len = len(data)

    def serialize(self, max_size: int = FRAME_MAX_ALLOWED_LEN) -> bytes:
        """Serialize the extension body and its original flag byte."""
        self.body_len = len(self.body)
        return self._serialize(self.body, self.flag_byte, max_size)


def _raw_data_repr(data: bytes | None) -> str:
    if not data:
        return "None"
    r = binascii.hexlify(data[:10]).decode("ascii")
    if len(data) > 10:
        r += "..."
    return "<hex:" + r + ">"


# https://www.iana.org/assignments/http2-parameters
_FRAME_CLASSES: list[type[Frame]] = [
    DataFrame,
    HeadersFrame,
    PriorityFrame,
    RstStreamFrame,
    SettingsFrame,
    PushPromiseFrame,
    PingFrame,
    GoAwayFrame,
    WindowUpdateFrame,
    ContinuationFrame,
    AltSvcFrame,
    OriginFrame,
    PriorityUpdateFrame,
]
#: FRAMES maps the type byte for each frame to the class used to represent that
#: frame.
FRAMES = {cls.type: cls for cls in _FRAME_CLASSES}
