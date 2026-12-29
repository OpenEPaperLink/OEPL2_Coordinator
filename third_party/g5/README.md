# Group5 (G5) encoder

`g5.py` is a Python port of the Group5 1-bpp image encoder (`g5enc.inl`) by **Larry Bank, BitBank Software, Inc.**,
as used in OpenEPaperLink. The tags decode it with the C decoder from the same codec.

**License:** the Business Source License 1.1 ([LICENSE](LICENSE)), as the original: free to use, but not in a
Commercial Product or Service (see the license for the exact terms). On the Change Date, **2028-10-01**, it becomes
the Apache License 2.0 ([APL.txt](APL.txt)). For other licensing, see https://bitbanksoftware.com/.

This is the only part of the coordinator under this license, and it is optional: without this folder the coordinator
sends images as zlib or raw instead (a little larger), and everything else works the same.
