"""Decode the readable ViewText streams of HWP distribution documents.

The distribution wrapper stores its viewing key in a 256-byte obfuscated
record. This is distinct from password-encrypted or DRM-protected documents.
"""

import struct
import zlib

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from openhanji.exceptions import CorruptedFileError, NotSupportedError
from openhanji.parsers.hwp_records import decompress


def decode_distribution(
    data: bytes,
    context: str,
    *,
    compressed: bool = False,
    limit: int = 64 * 1024 * 1024,
) -> bytes:
    """Validate and decode AES-128 ECB with checked writer-specific padding."""
    if len(data) < 276 or struct.unpack_from("<I", data)[0] != (256 << 20) | 28:
        raise CorruptedFileError(f"{context}: invalid distribution header")
    encrypted = data[260:]
    if len(encrypted) % 16:
        raise CorruptedFileError(f"{context}: truncated distribution ciphertext")
    head = bytearray(data[4:260])
    seed = struct.unpack_from("<I", head)[0]
    key_offset = 4 + (seed & 15)
    position = 0
    while position < 256:
        seed = (214013 * seed + 2531011) & 0xFFFFFFFF
        mask = (seed >> 16) & 255
        seed = (214013 * seed + 2531011) & 0xFFFFFFFF
        end = min(256, position + ((seed >> 16) & 15) + 1)
        for index in range(max(4, position), end):
            head[index] ^= mask
        position = end
    decryptor = Cipher(
        algorithms.AES(bytes(head[key_offset : key_offset + 16])), modes.ECB()
    ).decryptor()
    plain = decryptor.update(encrypted) + decryptor.finalize()
    padding = plain[-1]
    if 1 <= padding <= 16 and plain[-padding:] == bytes([padding]) * padding:
        plain = plain[:-padding]
        return decompress(plain, context, limit) if compressed else plain
    if compressed:
        # Some Hancom writers align raw DEFLATE, CRC32, and ISIZE to
        # separate AES blocks. Validate every zero and both integrity fields;
        # do not discard arbitrary bytes after the compressed stream.
        try:
            inflater = zlib.decompressobj(-15)
            result = inflater.decompress(plain, limit + 1)
        except zlib.error as exc:
            raise CorruptedFileError(
                f"{context}: invalid distribution DEFLATE"
            ) from exc
        if len(result) > limit or inflater.unconsumed_tail:
            raise NotSupportedError(f"{context}: decompressed byte limit ({limit})")
        tail = inflater.unused_data
        padding_size = (-(len(plain) - len(tail))) % 16
        expected = (
            bytes(padding_size)
            + struct.pack("<I", zlib.crc32(result))
            + bytes(12)
            + struct.pack("<I", len(result) & 0xFFFFFFFF)
            + bytes(12)
        )
        if inflater.eof and tail == expected:
            return result
    raise CorruptedFileError(f"{context}: invalid distribution padding or trailer")
