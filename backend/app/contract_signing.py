"""Contract signing service.

To be filled in (S5):
  - store and read contract revisions through the A1 storage path (encrypted copies, sha256)
  - sign(db, contract, user, password): unwrap the key, prepare the revision (app.pdf_sign),
    build the CMS (app.der, app.sig_crypto), patch it in, store the new revision
  - verify_pdf(data, expected): per-signature status (VALID, TAMPERED, BAD_SIGNATURE,
    MODIFIED_AFTER_SIGNING, WRONG_SIGNER, UNKNOWN_SIGNER, MALFORMED, NOT_SIGNED), rules 2 and 5
No endpoints here; routers call into this module.
"""
