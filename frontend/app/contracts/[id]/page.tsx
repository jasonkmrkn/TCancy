'use client';

import { useParams } from 'next/navigation';
import { useCallback, useEffect, useState } from 'react';
import { ArrowClockwise, DownloadSimple, PencilSimpleLine, ProhibitInset, X } from '@phosphor-icons/react';
import { stagger } from '@/components/AuthShell';
import SignDialog from '@/components/contracts/SignDialog';
import SignaturePanel from '@/components/contracts/SignaturePanel';
import { FormAlert } from '@/components/FormField';
import { SECTION_LABEL } from '@/components/home/Band';
import SigningKeyForm from '@/components/SigningKeyForm';
import { BTN_DANGER_OUTLINE, BTN_OUTLINE, BTN_PRIMARY, CARD, PageHeader, PageSkeleton, Pill, SignInNotice } from '@/components/ui';
import { ApiError, messageFor } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import {
    allowedActions,
    CONTRACT_STATUS_LABEL,
    contracts,
    formatSize,
    PARTY_LABEL,
    saveBlob,
    signingKey,
    type Contract,
    type Party,
    type SigningKey,
    type VerificationResult,
} from '@/lib/contracts';

function errText(e: unknown, fallback: string): string {
    return e instanceof ApiError ? messageFor(e.code, e.message) : fallback;
}

function formatDate(value: string | null): string {
    if (!value) return '';
    return new Date(value).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
}

const CLOSE_TEXT: Record<string, string> = {
    rejected_by_applicant: 'Rejected by the applicant.',
    cancelled_by_owner: 'Cancelled by the vacancy owner.',
};

/** One sentence on whose turn it is, from the viewer's side. */
function turnText(c: Contract): string {
    const owner = c.role === 'owner';
    switch (c.status) {
        case 'draft':
            return owner
                ? 'Check the contract, then sign it. Once you sign, it goes to the applicant and the file is locked.'
                : 'The vacancy owner has not signed yet.';
        case 'awaiting_applicant':
            return owner
                ? 'Waiting for the applicant to sign or reject. You can cancel until they sign.'
                : 'The vacancy owner signed. Check their signature below, then sign or reject.';
        case 'completed':
            return 'Both parties signed. The PDF carries both signatures.';
        default:
            return 'This contract is closed. A new contract needs a new upload.';
    }
}

export default function ContractPage() {
    const { id } = useParams<{ id: string }>();
    const { user, loading } = useAuth();

    const [contract, setContract] = useState<Contract | null>(null);
    const [verif, setVerif] = useState<VerificationResult | null>(null);
    const [verifError, setVerifError] = useState('');
    const [key, setKey] = useState<SigningKey | null | undefined>(undefined); // undefined: not loaded
    const [error, setError] = useState('');
    const [notFound, setNotFound] = useState(false);
    const [notice, setNotice] = useState('');
    const [busy, setBusy] = useState(false);
    const [signOpen, setSignOpen] = useState(false);

    const active = !!user && user.status === 'active';

    const loadVerification = useCallback(async () => {
        setVerifError('');
        try {
            setVerif(await contracts.verification(id));
        } catch (e) {
            setVerif(null);
            setVerifError(errText(e, 'The signatures could not be checked.'));
        }
    }, [id]);

    const load = useCallback(async () => {
        setError('');
        setNotFound(false);
        try {
            setContract(await contracts.get(id));
        } catch (e) {
            if (e instanceof ApiError && e.status === 404) setNotFound(true);
            else setError(errText(e, 'Could not load this contract.'));
            return;
        }
        loadVerification();
        try {
            setKey(await signingKey.get());
        } catch {
            setKey(undefined);
        }
    }, [id, loadVerification]);

    useEffect(() => {
        if (active) load();
    }, [active, load]);

    const actions = contract ? allowedActions(contract) : { sign: false, reject: false, cancel: false };
    const keyUsable = !!key && !key.expired;
    const ownerSig = verif?.signatures.find((s) => s.party === 'owner');
    // The applicant may only sign over a valid owner signature. The server checks it again.
    const ownerValid = ownerSig?.status === 'VALID';
    const blockedByOwner = contract?.role === 'applicant' && actions.sign && !!verif && !ownerValid;
    const needKey = actions.sign && key !== undefined && !keyUsable && !blockedByOwner;
    const canSign = actions.sign && keyUsable && !blockedByOwner && !!verif;

    const signedParties = new Set<Party>((contract?.signatures ?? []).map((s) => s.party));
    const waiting = (['owner', 'applicant'] as Party[]).filter((p) => !signedParties.has(p) && contract?.status !== 'rejected' && contract?.status !== 'cancelled');

    /** Runs the signing call. Returns a message for the dialog, or null when it worked. */
    async function sign(password: string): Promise<string | null> {
        try {
            const updated = await contracts.sign(id, password);
            setContract(updated);
            setSignOpen(false);
            setNotice('Signed. Your signature is now part of the PDF.');
            await loadVerification();
            return null;
        } catch (e) {
            if (e instanceof ApiError) {
                if (e.code === 'NO_SIGNING_KEY' || e.code === 'SIGNING_KEY_EXPIRED') {
                    setSignOpen(false);
                    setKey(await signingKey.get().catch(() => null));
                    return null;
                }
                if (e.code === 'CONTRACT_STATE' || e.code === 'OWNER_SIGNATURE_INVALID') {
                    setSignOpen(false);
                    setError(messageFor(e.code, e.message));
                    load();
                    return null;
                }
                return messageFor(e.code, e.message);
            }
            return 'Signing failed. Try again.';
        }
    }

    async function closeContract(kind: 'reject' | 'cancel') {
        const ask =
            kind === 'reject'
                ? 'Reject this contract? It closes and cannot be signed any more.'
                : 'Cancel this contract? It closes and cannot be signed any more.';
        if (!window.confirm(ask)) return;
        setBusy(true);
        setError('');
        setNotice('');
        try {
            setContract(await (kind === 'reject' ? contracts.reject(id) : contracts.cancel(id)));
            setNotice(kind === 'reject' ? 'Contract rejected.' : 'Contract cancelled.');
            await loadVerification();
        } catch (e) {
            setError(errText(e, 'That did not work. Try again.'));
            load();
        } finally {
            setBusy(false);
        }
    }

    async function download() {
        setBusy(true);
        setError('');
        try {
            saveBlob(await contracts.file(id), `contract-${id}.pdf`);
        } catch (e) {
            setError(errText(e, 'The PDF could not be downloaded.'));
        } finally {
            setBusy(false);
        }
    }

    if (loading) return <PageSkeleton />;
    if (!user) return <SignInNotice title="Contract">Sign in to see this contract.</SignInNotice>;
    if (!active) return <SignInNotice title="Contract">Only active accounts can open contracts.</SignInNotice>;
    if (notFound) return <SignInNotice title="Contract not found">This contract does not exist, or it is not yours.</SignInNotice>;
    if (error && !contract) {
        return (
            <div className="flex flex-col items-start gap-3 py-4">
                <FormAlert>{error}</FormAlert>
                <button type="button" onClick={load} className={BTN_OUTLINE}>
                    <ArrowClockwise size={16} /> Try again
                </button>
            </div>
        );
    }
    if (!contract) return <PageSkeleton />;

    const closed = contract.status === 'rejected' || contract.status === 'cancelled';

    return (
        <div className="flex flex-col gap-8">
            <PageHeader
                eyebrow="Employment contract"
                title={contract.status === 'completed' ? 'Contract signed' : 'Contract'}
                subtitle={contract.role ? `You are the ${PARTY_LABEL[contract.role].toLowerCase()}.` : undefined}
                action={
                    <Pill tone={contract.status === 'completed' ? 'solid' : closed ? 'muted' : 'outline'}>
                        {CONTRACT_STATUS_LABEL[contract.status]}
                    </Pill>
                }
            />

            {notice && (
                <p role="status" className="rounded-full bg-zinc-100 px-5 py-3 text-sm text-zinc-700">
                    {notice}
                </p>
            )}
            {error && <FormAlert>{error}</FormAlert>}

            <section className={`rise ${CARD}`} style={stagger(1)}>
                <p className={SECTION_LABEL}>Status</p>
                <p className="mt-3 max-w-[62ch] text-lg font-medium leading-snug tracking-tight text-zinc-900">{turnText(contract)}</p>
                {closed && contract.close_reason && (
                    <p className="mt-2 text-sm text-zinc-600">{CLOSE_TEXT[contract.close_reason] ?? contract.close_reason}</p>
                )}

                <dl className="mt-6 grid gap-x-8 gap-y-3 text-sm sm:grid-cols-2">
                    <div>
                        <dt className="text-[13px] font-medium text-zinc-900">Created</dt>
                        <dd className="text-zinc-600">{formatDate(contract.created_at)}</dd>
                    </div>
                    {contract.sent_at && (
                        <div>
                            <dt className="text-[13px] font-medium text-zinc-900">Sent to the applicant</dt>
                            <dd className="text-zinc-600">{formatDate(contract.sent_at)}</dd>
                        </div>
                    )}
                    {contract.completed_at && (
                        <div>
                            <dt className="text-[13px] font-medium text-zinc-900">Completed</dt>
                            <dd className="text-zinc-600">{formatDate(contract.completed_at)}</dd>
                        </div>
                    )}
                    {contract.closed_at && (
                        <div>
                            <dt className="text-[13px] font-medium text-zinc-900">Closed</dt>
                            <dd className="text-zinc-600">{formatDate(contract.closed_at)}</dd>
                        </div>
                    )}
                    <div>
                        <dt className="text-[13px] font-medium text-zinc-900">File</dt>
                        <dd className="text-zinc-600">PDF · {formatSize(contract.size)}</dd>
                    </div>
                    <div className="min-w-0">
                        <dt className="text-[13px] font-medium text-zinc-900">SHA-256 of the latest revision</dt>
                        <dd className="break-all font-mono text-xs text-zinc-600">{contract.sha256}</dd>
                    </div>
                </dl>

                <div className="mt-6 flex flex-wrap gap-3">
                    <button type="button" onClick={download} disabled={busy} className={BTN_OUTLINE}>
                        <DownloadSimple size={16} /> Download PDF
                    </button>
                    {actions.sign && (
                        <button type="button" onClick={() => setSignOpen(true)} disabled={busy || !canSign} className={BTN_PRIMARY}>
                            <PencilSimpleLine size={16} /> Sign contract
                        </button>
                    )}
                    {actions.reject && (
                        <button type="button" onClick={() => closeContract('reject')} disabled={busy} className={BTN_DANGER_OUTLINE}>
                            <X size={16} /> Reject
                        </button>
                    )}
                    {actions.cancel && (
                        <button type="button" onClick={() => closeContract('cancel')} disabled={busy} className={BTN_DANGER_OUTLINE}>
                            <ProhibitInset size={16} /> Cancel contract
                        </button>
                    )}
                </div>

                {blockedByOwner && (
                    <p className="mt-4 text-sm text-red-700">
                        You cannot sign: the vacancy owner&apos;s signature is not valid. Reject the contract or ask them to make a new one.
                    </p>
                )}
                {actions.sign && !verif && !verifError && <p className="mt-4 text-sm text-zinc-500">Checking the signatures…</p>}
            </section>

            {needKey && (
                <section className={`rise ${CARD} border-zinc-900`} style={stagger(2)}>
                    <h2 className="text-xl font-semibold tracking-tight text-zinc-900">
                        {key ? 'Your signing key has expired' : 'Create a signing key to sign'}
                    </h2>
                    <p className="mt-3 max-w-[60ch] text-sm leading-relaxed text-zinc-500">
                        A signing key proves the signature is yours. Create it now with your account password, then come back to sign.
                    </p>
                    <div className="mt-6">
                        <SigningKeyForm
                            replacing={!!key}
                            onCreated={(k) => {
                                setKey(k);
                                setNotice('Signing key created. You can sign now.');
                            }}
                        />
                    </div>
                </section>
            )}

            <section className={`rise ${CARD}`} style={stagger(3)}>
                <div className="flex flex-wrap items-center justify-between gap-3">
                    <div>
                        <p className={SECTION_LABEL}>Signatures</p>
                        <h2 className="mt-3 text-2xl font-semibold tracking-tight text-zinc-900">Checked by TCancy</h2>
                    </div>
                    <button type="button" onClick={loadVerification} className={BTN_OUTLINE}>
                        <ArrowClockwise size={16} /> Check again
                    </button>
                </div>
                <div className="mt-6">
                    {verifError && <FormAlert>{verifError}</FormAlert>}
                    {!verif && !verifError && <div aria-hidden className="h-32 animate-pulse rounded-2xl bg-zinc-200/60" />}
                    {verif && <SignaturePanel result={verif} waiting={waiting} />}
                </div>
            </section>

            {signOpen && (
                <SignDialog
                    title="Sign this contract"
                    description="Your password opens your signing key for this one request, and your signature is added to the PDF. It is not stored."
                    confirmLabel="Sign contract"
                    onSubmit={sign}
                    onClose={() => setSignOpen(false)}
                />
            )}
        </div>
    );
}
