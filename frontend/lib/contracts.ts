/**
 * API layer for the signed employment contract (A3, S7).
 *
 *   Signing key   POST/GET /me/signing-key, GET /me/signing-key/certificate
 *   Contracts     POST /applications/{id}/contract, GET /me/contracts, GET /contracts/{id},
 *                 /file, /verification, POST /contracts/{id}/sign | reject | cancel
 *   Free check    POST /signatures/verify (any PDF, not stored)
 *
 * Signing happens on the server: the account password opens the signing key for one request.
 * This module never keeps a password: callers pass it straight to the call and drop it.
 */
import { api, ApiError, toError } from '@/lib/api';

export const CONTRACT_MAX_BYTES = 10 * 1024 * 1024;

/* ------------------------------------------------------------------ */
/* Signing key                                                         */
/* ------------------------------------------------------------------ */

export type SigningKey = {
    id: string;
    algorithm: string;
    /** SHA-256 hex of the SPKI DER. */
    fingerprint: string;
    /** Certificate serial, hex. */
    cert_serial: string;
    created_at: string;
    expires_at: string;
    expired: boolean;
};

export const signingKey = {
    /** The active key, or null when the user has none yet (404 SIGNING_KEY_NOT_FOUND). */
    async get(): Promise<SigningKey | null> {
        try {
            return await api<SigningKey>('/me/signing-key');
        } catch (e) {
            if (e instanceof ApiError && e.status === 404) return null;
            throw e;
        }
    },
    /** Makes a new RSA-3072 key and certificate and revokes the old key. 403 INVALID_PASSWORD, 429. */
    create: (password: string) => api<SigningKey>('/me/signing-key', { method: 'POST', body: { password } }),
    /** The X.509 certificate (DER) for importing into Adobe or Foxit. */
    certificate: () => fetchBlob('/me/signing-key/certificate'),
};

/* ------------------------------------------------------------------ */
/* Contracts                                                           */
/* ------------------------------------------------------------------ */

export type ContractStatus = 'draft' | 'awaiting_applicant' | 'completed' | 'rejected' | 'cancelled';
export type Party = 'owner' | 'applicant';

export type ContractSignature = {
    party: Party;
    signer: string;
    signed_at: string;
    revision: number;
};

export type Contract = {
    id: string;
    application_id: string;
    status: ContractStatus;
    /** What the signed-in user is in this contract. */
    role: Party | null;
    size: number;
    sha256: string;
    created_at: string;
    sent_at: string | null;
    completed_at: string | null;
    closed_at: string | null;
    close_reason: string | null;
    signatures: ContractSignature[];
};

export type SignatureStatus =
    | 'VALID'
    | 'TAMPERED'
    | 'BAD_SIGNATURE'
    | 'MODIFIED_AFTER_SIGNING'
    | 'WRONG_SIGNER'
    | 'UNKNOWN_SIGNER'
    | 'MALFORMED';

export type VerifiedSignature = {
    index: number;
    party: Party | null;
    status: SignatureStatus;
    signer: { username: string | null; fingerprint: string } | null;
    signed_at: string | null;
    /** How many revisions of the file this signature covers. */
    covers_revision: number | null;
    reasons: string[];
};

export type VerificationResult = {
    overall: SignatureStatus | 'NOT_SIGNED';
    signatures: VerifiedSignature[];
};

export const contracts = {
    list: () => api<Contract[]>('/me/contracts'),
    get: (id: string) => api<Contract>(`/contracts/${encodeURIComponent(id)}`),
    verification: (id: string) => api<VerificationResult>(`/contracts/${encodeURIComponent(id)}/verification`),
    /** The vacancy owner uploads a PDF for an accepted application. A new upload replaces a draft. */
    upload: (applicationId: string, file: File) => {
        const form = new FormData();
        form.append('file', file);
        return api<Contract>(`/applications/${encodeURIComponent(applicationId)}/contract`, { method: 'POST', body: form });
    },
    /** Signs the latest revision. 403 INVALID_PASSWORD, 409 NO_SIGNING_KEY / SIGNING_KEY_EXPIRED / CONTRACT_STATE, 429. */
    sign: (id: string, password: string) =>
        api<Contract>(`/contracts/${encodeURIComponent(id)}/sign`, { method: 'POST', body: { password } }),
    reject: (id: string) => api<Contract>(`/contracts/${encodeURIComponent(id)}/reject`, { method: 'POST' }),
    cancel: (id: string) => api<Contract>(`/contracts/${encodeURIComponent(id)}/cancel`, { method: 'POST' }),
    /** The latest revision of the PDF. */
    file: (id: string) => fetchBlob(`/contracts/${encodeURIComponent(id)}/file`),
};

/** Checks any PDF, signed or not, without storing it. */
export function verifySignatures(file: File): Promise<VerificationResult> {
    const form = new FormData();
    form.append('file', file);
    return api<VerificationResult>('/signatures/verify', { method: 'POST', body: form });
}

/* ------------------------------------------------------------------ */
/* What each party may do                                              */
/* ------------------------------------------------------------------ */

/** The same table as the server's _ALLOWED. The server still refuses a wrong move with 409 CONTRACT_STATE. */
export function allowedActions(c: Pick<Contract, 'role' | 'status'>): { sign: boolean; reject: boolean; cancel: boolean } {
    const owner = c.role === 'owner';
    const applicant = c.role === 'applicant';
    return {
        sign: (owner && c.status === 'draft') || (applicant && c.status === 'awaiting_applicant'),
        reject: applicant && c.status === 'awaiting_applicant',
        cancel: owner && (c.status === 'draft' || c.status === 'awaiting_applicant'),
    };
}

export const CONTRACT_STATUS_LABEL: Record<ContractStatus, string> = {
    draft: 'Draft',
    awaiting_applicant: 'Waiting for the applicant',
    completed: 'Completed',
    rejected: 'Rejected',
    cancelled: 'Cancelled',
};

export const SIGNATURE_STATUS_LABEL: Record<SignatureStatus | 'NOT_SIGNED', string> = {
    VALID: 'Valid',
    TAMPERED: 'Tampered',
    BAD_SIGNATURE: 'Bad signature',
    MODIFIED_AFTER_SIGNING: 'Modified after signing',
    WRONG_SIGNER: 'Wrong signer',
    UNKNOWN_SIGNER: 'Unknown signer',
    MALFORMED: 'Malformed',
    NOT_SIGNED: 'Not signed',
};

/** One plain sentence for each result, so a failed check says why. */
export const SIGNATURE_STATUS_HELP: Record<SignatureStatus | 'NOT_SIGNED', string> = {
    VALID: 'The signature is correct and the document was not changed after it was made.',
    TAMPERED: 'A byte inside the signed range was changed.',
    BAD_SIGNATURE: 'The signature does not match the certificate it carries.',
    MODIFIED_AFTER_SIGNING: 'Something was added or changed after this signature was made.',
    WRONG_SIGNER: 'The signature is mathematically correct but made by someone other than the expected person.',
    UNKNOWN_SIGNER: 'The key is not a TCancy signing key.',
    MALFORMED: 'The file or the signature structure could not be read.',
    NOT_SIGNED: 'This PDF has no signature.',
};

export const PARTY_LABEL: Record<Party, string> = { owner: 'Vacancy owner', applicant: 'Applicant' };

/* ------------------------------------------------------------------ */
/* Files                                                               */
/* ------------------------------------------------------------------ */

async function fetchBlob(path: string): Promise<Blob> {
    let res: Response;
    try {
        res = await fetch(`/api/v1${path}`, { credentials: 'include' });
    } catch {
        throw new ApiError(0, 'NETWORK', 'Cannot reach the server. Check your connection.');
    }
    if (!res.ok) throw await toError(res);
    return res.blob();
}

/** Hands a blob to the browser's download. */
export function saveBlob(blob: Blob, filename: string): void {
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** Why a chosen file cannot be used as a contract, or null when it looks fine. The server decides for real. */
export async function checkPdfFile(file: File): Promise<string | null> {
    if (file.size === 0) return 'The file is empty.';
    if (file.size > CONTRACT_MAX_BYTES) return 'The file is too large. The limit is 10 MiB.';
    const head = new Uint8Array(await file.slice(0, 5).arrayBuffer());
    const isPdf = head.length === 5 && String.fromCharCode(...head) === '%PDF-';
    return isPdf ? null : 'Use a PDF file.';
}

export function formatSize(n: number): string {
    if (n >= 1024 * 1024) return (n / (1024 * 1024)).toFixed(1).replace(/\.0$/, '') + ' MiB';
    if (n >= 1024) return (n / 1024).toFixed(0) + ' KiB';
    return n + ' B';
}
