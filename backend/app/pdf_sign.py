"""PDF structure for signatures, without any cryptography.

To be filled in (S3), with pypdf for reading and writing:
  - normalise an uploaded PDF once (rewrite with pypdf, classic xref) before anything is signed
  - add a signature revision as an incremental update: /Sig dictionary (/Adobe.PPKLite,
    /adbe.pkcs7.detached), placeholder /Contents of config.SIG_PLACEHOLDER_BYTES, /ByteRange,
    then patch both in place
  - extract every signature (ByteRange, Contents, revision end)
  - structure checks and the comparison between revisions (plan section 5, rules 1, 3 and 4)
"""
