const PQ_TRANSFER = 16;
const HLG_TRANSFER = 18;
const BT2020_PRIMARIES = 9;

function findAscii(bytes, text) {
  const target = new TextEncoder().encode(text);
  for (let index = 0; index <= bytes.length - target.length; index += 1) {
    let matched = true;
    for (let offset = 0; offset < target.length; offset += 1) {
      if (bytes[index + offset] !== target[offset]) {
        matched = false;
        break;
      }
    }
    if (matched) return index;
  }
  return -1;
}

function readUint16(view, offset) {
  return offset + 2 <= view.byteLength ? view.getUint16(offset, false) : null;
}

export function detectHdr(bytes) {
  if (!(bytes instanceof Uint8Array) || bytes.length < 16) {
    return { hdr: false, transfer: null, primaries: null, reason: "unknown" };
  }
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const colr = findAscii(bytes, "colr");
  if (colr >= 0 && colr + 16 <= bytes.length) {
    const type = String.fromCharCode(bytes[colr + 4], bytes[colr + 5], bytes[colr + 6], bytes[colr + 7]);
    if (type === "nclx" || type === "nclc") {
      const primaries = readUint16(view, colr + 8);
      const transfer = readUint16(view, colr + 10);
      const matrix = readUint16(view, colr + 12);
      const isHdr =
        transfer === PQ_TRANSFER ||
        transfer === HLG_TRANSFER ||
        primaries === BT2020_PRIMARIES;
      return {
        hdr: isHdr,
        transfer,
        primaries,
        matrix,
        reason: isHdr ? "colr" : "sdr",
      };
    }
  }

  // HDRvivid / HDR10 files often carry static or dynamic metadata boxes even
  // when the colr box is absent or uses a non-nclx profile.
  if (findAscii(bytes, "mdcv") >= 0 || findAscii(bytes, "clli") >= 0) {
    return { hdr: true, transfer: null, primaries: null, reason: "hdr-metadata" };
  }

  return { hdr: false, transfer: null, primaries: null, reason: "unknown" };
}