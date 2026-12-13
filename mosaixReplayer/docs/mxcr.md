# MXCRAW01 v2 DATA profile

The measured input was `run540_head1500M.mxcr` (1,500,000,000 bytes), chip
`BAM16_L1W11_S5`, index 0, acquired in continuous payload mode at 40 MHz with
1,000 cycles/window. Metadata reports `v2.4.3-1136-g62b963fa-dirty`.
The downloaded handoff's standard-library `extract_mxcr_prefix.py` copied the
original file header and first 5,000 complete DATA records to
`result/mxcr_run540_prefix_01/sample.mxcr`. The extraction preserved the original
bytes through exclusive offset 150,651 and stopped at the requested count.

- Prefix SHA-256 `0aea6702ad0094bab0ef2fa51d88d49bf4dba21bcdfa95e3ee953afcd2d7713a`.
- Uninterpreted tail [150651, 1500000000) SHA-256 `597d1fd8118c11a737774ded167be345df06b01ac808e51f94f10c7647965ee3`.
- Header 583 bytes (48 fixed + 535 JSON). The saved JSON bytes give CRC32
  `8c55670f`. UUID byte order matches the metadata UUID in this sample.
- 4,989 empty records, 11 hit packets and 12 pixels. The actual record at
  offset `0xe1d` matched the handoff's independent 36-byte example. All 12
  decoded positions matched the handoff table in order.

```bash
python3 -B -m unittest mosaixReplayer.tests.test_mxcr -v
bash environment/run.sh python3 -B -m mosaixReplayer.mxcr result/mxcr_run540_prefix_01/sample.mxcr
```

The fixed header is little-endian `<8sHHIIIQ16s`. The reader preserves extra
header bytes and reports their length. DATA (kind 1) uses `<HHIIIIII` followed
by twice the declared word count in bytes. Wrapper fields are retained as
unsigned raw integers. In this profile the low 16 info bits give the local
window, tag is `16 × GTA + 1`, and the chip word's 8-bit window matches the
low 8 wrapper bits. GTA and UTA are checked against the tile address. A
single `0xExxx` word denotes EMPTY_INTEGRATION_WINDOW. Hit words are checked
against Region widths 38/38/40/40 and rows 0–443.

Parsing stops with the failing offset at an unknown kind or incomplete
record. Record-boundary EOF confirms the end of the supplied bytes.
Packet Checksum bytes are retained as `not_checked`. The high info bits,
field, sequence scope, non-DATA wrappers, hardware mapping and hardware
readout completion remain unverified. The test fixture in
`tests/test_mxcr.py` reconstructs the fixed byte example from the handoff.
Measured files and extraction receipts are local under ignored `result/`.
