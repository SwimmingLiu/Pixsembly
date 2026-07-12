# Baseline result (without `validating-ui-ir`)

The baseline stopped at the duplicate component ID and proposed renaming the second component. It did not report the missing token or nonexistent prepared asset in the same result. By suggesting an inline repair, it changed extraction intent instead of preserving the source artifact and routing structured errors back to the owning stage. It produced no immutable report and recorded no source checksum.
