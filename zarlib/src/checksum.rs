pub(crate) fn xxh3_64(input: &[u8]) -> u64 {
    xxh3::hash64_with_seed(input, 0)
}

#[cfg(test)]
mod tests {
    use super::xxh3_64;

    #[test]
    fn runtime_dispatched_xxh3_matches_existing_archive_checksums() {
        let input: Vec<u8> = (0usize..1_000_001)
            .map(|index| (index.wrapping_mul(37) & 0xff) as u8)
            .collect();
        let lengths = [
            0, 1, 3, 4, 8, 16, 32, 64, 127, 128, 239, 240, 241, 255, 256, 257, 1024, 65_535,
            65_536, 1_000_000,
        ];

        for length in lengths {
            let bytes = &input[1..length + 1];
            assert_eq!(
                xxh3_64(bytes),
                xxhash_rust::xxh3::xxh3_64(bytes),
                "checksum differs at input length {length}"
            );
        }
    }
}
