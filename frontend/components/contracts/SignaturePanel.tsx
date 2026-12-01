import { formatFingerprint } from '@/lib/keys';
import {
    PARTY_LABEL,
    SIGNATURE_STATUS_HELP,
    SIGNATURE_STATUS_LABEL,
    type Party,
    type SignatureStatus,
    type VerificationResult,
} from '@/lib/contracts';

export function StatusBadge({ status }: { status: SignatureStatus | 'NOT_SIGNED' }) {
    const tone =
        status === 'VALID'
            ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
            : status === 'NOT_SIGNED'
              ? 'border-zinc-300 bg-white text-zinc-600'
              : 'border-red-200 bg-red-50 text-red-800';
    return (
        <span className={`inline-flex rounded-full border px-2.5 py-0.5 text-[11px] font-medium uppercase tracking-wider ${tone}`}>
            {SIGNATURE_STATUS_LABEL[status]}
        </span>
    );
}

function formatDateTime(value: string | null): string {
    if (!value) return 'Unknown';
    return new Date(value).toLocaleString('en-GB', { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' });
}

/**
 * What the server found when it checked each signature in the PDF. Used on the contract page and
 * on the free verification page. `waiting` lists parties that have not signed yet, so an empty
 * slot reads as "not signed yet" and not as a missing result.
 */
export default function SignaturePanel({ result, waiting = [] }: { result: VerificationResult; waiting?: Party[] }) {
    return (
        <div>
            <div className="flex flex-wrap items-center gap-3">
                <span className="text-sm font-medium text-zinc-900">Overall</span>
                <StatusBadge status={result.overall} />
            </div>
            <p className="mt-2 max-w-[60ch] text-[13px] leading-relaxed text-zinc-500">{SIGNATURE_STATUS_HELP[result.overall]}</p>

            <ul className="mt-5 flex flex-col gap-3">
                {result.signatures.map((s) => (
                    <li key={s.index} className="rounded-2xl border border-zinc-200 p-5">
                        <div className="flex flex-wrap items-start justify-between gap-3">
                            <div className="min-w-0">
                                <p className="text-sm font-semibold text-zinc-900">
                                    Signature {s.index}
                                    {s.party && <span className="font-normal text-zinc-500"> · {PARTY_LABEL[s.party]}</span>}
                                </p>
                                <p className="mt-1 text-sm text-zinc-700">
                                    {s.signer?.username ? (
                                        <>
                                            Signed by <span className="font-mono">@{s.signer.username}</span>
                                        </>
                                    ) : (
                                        'Signer not recognised'
                                    )}
                                </p>
                            </div>
                            <StatusBadge status={s.status} />
                        </div>
                        <p className="mt-2 text-[13px] text-zinc-500">{SIGNATURE_STATUS_HELP[s.status]}</p>
                        {s.reasons.length > 0 && (
                            <ul className="mt-2 list-disc pl-5 text-[13px] text-red-800">
                                {s.reasons.map((r) => (
                                    <li key={r}>{r}</li>
                                ))}
                            </ul>
                        )}
                        <dl className="mt-3 grid gap-x-6 gap-y-1 text-xs text-zinc-600 sm:grid-cols-2">
                            <div>
                                <dt className="inline font-medium text-zinc-900">Signed at </dt>
                                <dd className="inline">{formatDateTime(s.signed_at)}</dd>
                            </div>
                            <div>
                                <dt className="inline font-medium text-zinc-900">Covers revision </dt>
                                <dd className="inline">{s.covers_revision ?? 'Unknown'}</dd>
                            </div>
                        </dl>
                        {s.signer && (
                            <p className="mt-2 break-all font-mono text-[11px] leading-relaxed text-zinc-500">
                                {formatFingerprint(s.signer.fingerprint)}
                            </p>
                        )}
                    </li>
                ))}
                {waiting.map((p) => (
                    <li key={p} className="rounded-2xl border border-dashed border-zinc-300 p-5">
                        <div className="flex flex-wrap items-center justify-between gap-3">
                            <p className="text-sm font-semibold text-zinc-900">{PARTY_LABEL[p]}</p>
                            <StatusBadge status="NOT_SIGNED" />
                        </div>
                        <p className="mt-1 text-[13px] text-zinc-500">Has not signed yet.</p>
                    </li>
                ))}
            </ul>
        </div>
    );
}
