# BLE authentication crypto provenance

The codec uses the streaming HMAC-SHA-256 API from **Sweet B v2**, published
by Western Digital, commit `f2f8a96c78b4b29584257be500e64c53bb9ca37f`.
`vendor/sweet-b/` preserves the selected files at their upstream paths without
edits. The BSD-3-Clause license is `sweet-b/LICENSE`.

- Upstream: `westerndigitalcorporation/sweet-b`, tag `v2`.
- Archive: `https://codeload.github.com/westerndigitalcorporation/sweet-b/tar.gz/f2f8a96c78b4b29584257be500e64c53bb9ca37f`
- Archive SHA-256: `20af8f76f681aad5ede8a6fb90f03082f2dae97c5535e5334f899e3501aade58`.
- Compile `sweet-b/src/{sb_hmac_sha256,sb_sha256}.c` with `sweet-b/include/`
  on the include path and without `SB_TEST`. Use C11 or newer for the upstream
  `_Static_assert`. The BSP's GCC 14.3 defaults to GNU C17.
- HMAC accepts the protocol's fixed, public 32-byte key without prehashing it;
  only keys longer than the SHA-256 block are prehashed. The adapter wipes the
  entire caller-owned HMAC state after each use. No ECC, HKDF or HMAC-DRBG
  source from Sweet B is compiled.

The existing `_compare` is still used for proofs and tags. It is the only
retained TinyCrypt function after section garbage collection. The files
`source/utils.c`, `include/tinycrypt/{constants,utils}.h`, and `LICENSE` match
Intel TinyCrypt v0.2.8 commit `b1fed54ce0f79e0e2ffbec7684bb4988a5f20607`
byte-for-byte (`source/` and `include/` correspond to the upstream `lib/` tree).
TinyCrypt HMAC and SHA-256 are no longer included or built.
