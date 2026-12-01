"""assignment 3 tahap S0: skema tanda tangan kontrak (kunci signing, kontrak, salinan, tanda tangan)

Revision ID: sign_01_schema
Revises: verify_02_grant_key_cascade
Create Date: 2026-12-01
"""
import logging

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "sign_01_schema"
down_revision = "verify_02_grant_key_cascade"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.runtime.migration")

CONTRACT_STATUSES = ("draft", "awaiting_applicant", "completed", "rejected", "cancelled")
PARTIES = ("owner", "applicant")


def _in(column, values):
    return "%s IN (%s)" % (column, ", ".join("'%s'" % v for v in values))


def upgrade() -> None:
    uuid_pk = postgresql.UUID(as_uuid=True)

    op.create_table(
        "user_signing_keys",
        sa.Column("id", uuid_pk, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("user_id", uuid_pk, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("algorithm", sa.Text(), nullable=False),
        sa.Column("public_key_spki", sa.LargeBinary(), nullable=False),
        sa.Column("certificate_der", sa.LargeBinary(), nullable=False),
        sa.Column("cert_serial", sa.Text(), nullable=False, unique=True),
        sa.Column("fingerprint", sa.Text(), nullable=False),
        sa.Column("private_key_wrapped", sa.LargeBinary(), nullable=False),
        sa.Column("kdf_salt", sa.LargeBinary(), nullable=False),
        sa.Column("kdf_iterations", sa.Integer(), nullable=False),
        sa.Column("wrap_nonce", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_user_signing_keys_user_id", "user_signing_keys", ["user_id"])
    op.create_index("ix_user_signing_keys_fingerprint", "user_signing_keys", ["fingerprint"])
    op.create_index(
        "uq_user_signing_keys_active", "user_signing_keys", ["user_id"],
        unique=True, postgresql_where=sa.text("revoked_at IS NULL"),
    )

    op.create_table(
        "contracts",
        sa.Column("id", uuid_pk, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("application_id", uuid_pk, sa.ForeignKey("applications.id", ondelete="CASCADE"), nullable=False),
        sa.Column("owner_id", uuid_pk, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("applicant_id", uuid_pk, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="draft"),
        sa.Column("ext", sa.Text(), nullable=False, server_default="pdf"),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("closed_at", sa.DateTime(timezone=True)),
        sa.Column("close_reason", sa.Text()),
        sa.CheckConstraint(_in("status", CONTRACT_STATUSES), name="ck_contracts_status"),
    )
    op.create_index("ix_contracts_application_id", "contracts", ["application_id"])
    op.create_index("ix_contracts_owner_id", "contracts", ["owner_id"])
    op.create_index("ix_contracts_applicant_id", "contracts", ["applicant_id"])
    op.create_index(
        "uq_contracts_application_current", "contracts", ["application_id"],
        unique=True, postgresql_where=sa.text("status IN ('draft', 'awaiting_applicant', 'completed')"),
    )

    op.create_table(
        "contract_copies",
        sa.Column("id", uuid_pk, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("contract_id", uuid_pk, sa.ForeignKey("contracts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("algorithm", sa.Text(), nullable=False),
        sa.Column("salt", sa.LargeBinary(), nullable=False),
        sa.Column("nonce", sa.LargeBinary()),
        sa.Column("storage_key", sa.Text(), nullable=False, unique=True),
        sa.Column("chunk_size", sa.Integer(), nullable=False, server_default=sa.text("4194304")),
        sa.Column("ciphertext_size", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("contract_id", "algorithm", name="uq_contract_copies_contract_algorithm"),
    )

    op.create_table(
        "contract_signatures",
        sa.Column("id", uuid_pk, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("contract_id", uuid_pk, sa.ForeignKey("contracts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("party", sa.Text(), nullable=False),
        sa.Column(
            "signing_key_id", uuid_pk,
            sa.ForeignKey("user_signing_keys.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("byte_range_end", sa.BigInteger(), nullable=False),
        sa.Column("signed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(_in("party", PARTIES), name="ck_contract_signatures_party"),
        sa.UniqueConstraint("contract_id", "party", name="uq_contract_signatures_contract_party"),
    )


def downgrade() -> None:
    log.warning(
        "downgrade drops the contract tables: signing keys, contracts and signatures are lost "
        "(encrypted contract files in UPLOAD_DIR stay on disk)"
    )
    op.drop_table("contract_signatures")
    op.drop_table("contract_copies")
    op.drop_index("uq_contracts_application_current", table_name="contracts")
    op.drop_index("ix_contracts_applicant_id", table_name="contracts")
    op.drop_index("ix_contracts_owner_id", table_name="contracts")
    op.drop_index("ix_contracts_application_id", table_name="contracts")
    op.drop_table("contracts")
    op.drop_index("uq_user_signing_keys_active", table_name="user_signing_keys")
    op.drop_index("ix_user_signing_keys_fingerprint", table_name="user_signing_keys")
    op.drop_index("ix_user_signing_keys_user_id", table_name="user_signing_keys")
    op.drop_table("user_signing_keys")
