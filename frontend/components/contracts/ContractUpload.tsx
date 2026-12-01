'use client';

import Link from 'next/link';
import { useState } from 'react';
import { ArrowRight, FilePdf, UploadSimple } from '@phosphor-icons/react';
import { useApplicationContract } from '@/components/contracts/useApplicationContract';
import { FormAlert } from '@/components/FormField';
import { SECTION_LABEL } from '@/components/home/Band';
import { BTN_OUTLINE, BTN_PRIMARY, Pill } from '@/components/ui';
import { ApiError, messageFor } from '@/lib/api';
import { checkPdfFile, CONTRACT_STATUS_LABEL, contracts, formatSize } from '@/lib/contracts';

const CLOSED_TEXT: Record<string, string> = {
    rejected: 'The last contract was rejected by the applicant.',
    cancelled: 'The last contract was cancelled.',
};

/**
 * The contract step of an accepted application, for the vacancy owner: upload the PDF, replace it
 * while it is still a draft, then open it to sign. Signing itself is on the contract page.
 */
export default function ContractUpload({ applicationId }: { applicationId: string }) {
    const { contract, setContract, loading, error: loadError, reload } = useApplicationContract(applicationId);
    const [file, setFile] = useState<File | null>(null);
    const [fileError, setFileError] = useState('');
    const [fileKey, setFileKey] = useState(0);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const [notice, setNotice] = useState('');

    const open = contract && (contract.status === 'draft' || contract.status === 'awaiting_applicant' || contract.status === 'completed');
    const canReplace = contract?.status === 'draft';
    const showForm = !open || canReplace;

    async function pick(f: File | null) {
        setNotice('');
        setError('');
        setFile(null);
        setFileError('');
        if (!f) return;
        const problem = await checkPdfFile(f);
        if (problem) {
            setFileError(problem);
            setFileKey((k) => k + 1);
            return;
        }
        setFile(f);
    }

    async function upload(e: React.FormEvent) {
        e.preventDefault();
        if (!file || busy) return;
        setBusy(true);
        setError('');
        setNotice('');
        try {
            setContract(await contracts.upload(applicationId, file));
            setFile(null);
            setFileKey((k) => k + 1);
            setNotice(canReplace ? 'Draft replaced.' : 'Contract uploaded as a draft. Open it to review and sign.');
        } catch (err) {
            setError(err instanceof ApiError ? messageFor(err.code, err.message) : 'The contract could not be uploaded. Try again.');
            if (err instanceof ApiError && err.code === 'CONTRACT_EXISTS') reload();
        } finally {
            setBusy(false);
        }
    }

    return (
        <section>
            <h3 className={SECTION_LABEL}>Employment contract</h3>

            {loading ? (
                <div aria-hidden className="mt-3 h-16 animate-pulse rounded-2xl bg-zinc-200/60" />
            ) : loadError ? (
                <div className="mt-3 flex flex-col items-start gap-3">
                    <FormAlert>{loadError}</FormAlert>
                    <button type="button" onClick={reload} className={BTN_OUTLINE}>
                        Try again
                    </button>
                </div>
            ) : (
                <div className="mt-3 flex flex-col gap-4">
                    {open && contract && (
                        <div className="flex flex-wrap items-center justify-between gap-4 rounded-2xl bg-zinc-100 px-5 py-4">
                            <div className="flex min-w-0 items-center gap-3">
                                <span aria-hidden className="grid h-10 w-10 shrink-0 place-items-center rounded-full bg-white text-zinc-700">
                                    <FilePdf size={20} />
                                </span>
                                <div className="min-w-0">
                                    <p className="flex flex-wrap items-center gap-2 text-sm font-medium text-zinc-900">
                                        Contract PDF <Pill tone={contract.status === 'completed' ? 'solid' : 'outline'}>{CONTRACT_STATUS_LABEL[contract.status]}</Pill>
                                    </p>
                                    <p className="font-mono text-xs text-zinc-500">{formatSize(contract.size)}</p>
                                </div>
                            </div>
                            <Link href={`/contracts/${contract.id}`} className={BTN_PRIMARY}>
                                {contract.status === 'draft' ? 'Review and sign' : 'Open contract'} <ArrowRight size={16} />
                            </Link>
                        </div>
                    )}

                    {!open && contract && CLOSED_TEXT[contract.status] && (
                        <p className="text-sm text-zinc-600">{CLOSED_TEXT[contract.status]} You can upload a new one.</p>
                    )}
                    {!open && !contract && (
                        <p className="text-sm text-zinc-500">
                            This applicant is accepted. Upload the employment contract as a PDF, sign it, and they sign after you.
                        </p>
                    )}

                    {showForm && (
                        <form onSubmit={upload} className="flex flex-col gap-3">
                            <label className="flex cursor-pointer items-center gap-3 rounded-2xl border border-dashed border-zinc-300 bg-zinc-50/60 px-4 py-3 text-sm text-zinc-600 focus-within:border-zinc-900 focus-within:ring-4 focus-within:ring-zinc-900/10 hover:border-zinc-500">
                                <UploadSimple size={18} className="shrink-0" />
                                <span className="min-w-0 flex-1 truncate">
                                    {file ? (
                                        <>
                                            <span className="font-medium text-zinc-900">{file.name}</span>{' '}
                                            <span className="font-mono text-xs text-zinc-500">{formatSize(file.size)}</span>
                                        </>
                                    ) : canReplace ? (
                                        'Choose a PDF to replace the draft'
                                    ) : (
                                        'Choose the contract PDF'
                                    )}
                                </span>
                                <input
                                    key={fileKey}
                                    className="sr-only"
                                    type="file"
                                    accept=".pdf,application/pdf"
                                    onChange={(e) => pick(e.target.files?.[0] ?? null)}
                                />
                            </label>
                            {fileError ? (
                                <p role="alert" className="text-[13px] text-red-700">
                                    {fileError}
                                </p>
                            ) : (
                                <p className="text-[13px] text-zinc-500">PDF up to 10 MiB. It stays editable until you sign.</p>
                            )}
                            {error && <FormAlert>{error}</FormAlert>}
                            <div className="flex flex-wrap items-center gap-3">
                                <button type="submit" disabled={!file || busy} className={canReplace ? BTN_OUTLINE : BTN_PRIMARY}>
                                    {busy ? 'Uploading…' : canReplace ? 'Replace draft' : 'Upload contract'}
                                </button>
                                <p role="status" aria-live="polite" className="text-sm text-zinc-600">
                                    {notice}
                                </p>
                            </div>
                        </form>
                    )}
                    {!showForm && notice && (
                        <p role="status" className="text-sm text-zinc-600">
                            {notice}
                        </p>
                    )}
                </div>
            )}
        </section>
    );
}
