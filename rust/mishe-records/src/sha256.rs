//! SHA-256 (FIPS 180-4), so a record's digest can be recomputed without a Python call.
//!
//! The crate's dependency graph is fetched (see CONTRACT.md); `sha2` keeps the
//! same fetched graph and picks its x86 SHA-NI backend at runtime when the
//! host has the extension, with its portable backend otherwise. The previous
//! scalar `compress` was 75% of a cold verification read (plan 10.356).

use sha2::{Digest, Sha256};

const HEX: &[u8; 16] = b"0123456789abcdef";

/// The SHA-256 digest of `data`, lowercase hex.
pub fn hex_digest(data: &[u8]) -> String {
    let digest = Sha256::digest(data);
    let mut out = String::with_capacity(64);
    for byte in digest {
        out.push(HEX[(byte >> 4) as usize] as char);
        out.push(HEX[(byte & 0x0f) as usize] as char);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::hex_digest;

    /// FIPS 180-4 vectors plus the 55/56/64-byte padding boundaries: the byte
    /// lengths where the one-block and two-block tails switch.
    #[test]
    fn digest_matches_fips_vectors_and_padding_boundaries() {
        assert_eq!(
            hex_digest(b""),
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        );
        assert_eq!(
            hex_digest(b"abc"),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
        assert_eq!(
            hex_digest(b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq"),
            "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1"
        );
        let a55 = [b'a'; 55];
        let a56 = [b'a'; 56];
        let a64 = [b'a'; 64];
        assert_eq!(
            hex_digest(&a55),
            "9f4390f8d30c2dd92ec9f095b65e2b9ae9b0a925a5258e241c9f1e910f734318"
        );
        assert_eq!(
            hex_digest(&a56),
            "b35439a4ac6f0948b6d6f9e3c6af0f5f590ce20f1bde7090ef7970686ec6738a"
        );
        assert_eq!(
            hex_digest(&a64),
            "ffe054fe7ae0cb6dc65c3af9b61d5209f439851db43d0ba5997337df154668eb"
        );
    }
}
