'use client';

import { useState } from 'react';
import { ArrowClockwise, UploadSimple } from '@phosphor-icons/react';
import { stagger } from '@/components/AuthShell';
import SignaturePanel from '@/components/contracts/SignaturePanel';
import { FormAlert } from '@/components/FormField';
import { SECTION_LABEL } from '@/components/home/Band';
import { BTN_OUTLINE, BTN_PRIMARY, CARD, EASE, PageHeader, PageSkeleton, SignInNotice } from '@/components/ui';
import { ApiError, messageFor } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import { checkPdfFile, formatSize, verifySignatures, type VerificationResult } from '@/lib/contracts';

async function sha256Hex(file: File): Promise<string | null> {
    try {
        const digest = await crypto.subtle.digest('SHA-256', await file.arrayBuffer());
        return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('');
    } catch {
        return null;
    }
}

export default function VerifySignaturePage() {
    const { user, loading } = useAuth();
    const [file, setFile] = useState<File | null>(null);
    const [fileError, setFileError] = useState('');
    const [fileKey, setFileKey] = useState(0);
    const [dragging, setDragging] = useState(false);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const [result, setResult] = useState<{ name: string; size: number; sha256: string | null; data: VerificationResult } | null>(null);

    async function pick(f: File | null) {
        setError('');
        setResult(null);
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

    async function check(e: React.FormEvent) {
        e.preventDefault();
        if (!file || busy) return;
        setBusy(true);
        setError('');
        setResult(null);
        try {
            const [data, sha256] = await Promise.all([verifySignatures(file), sha256Hex(file)]);
            setResult({ name: file.name, size: file.size, sha256, data });
        } catch (err) {
            setError(err instanceof ApiError ? messageFor(err.code, err.message) : 'The file could not be checked. Try again.');
        } finally {
            setBusy(false);
        }
    }

    function reset() {
        setFile(null);
        setResult(null);
        setError('');
        setFileError('');
        setFileKey((k) => k + 1);
    }

    if (loading) return <PageSkeleton />;
    if (!user) return <SignInNotice title="Verify a signature">Sign in to check a signed PDF.</SignInNotice>;

    return (
        <div className="flex flex-col gap-8">
            <PageHeader
                eyebrow="Contract signing"
                title="Verify a signed PDF"
                subtitle="Upload any PDF and TCancy checks every signature in it, signed by TCancy or not. The file is checked and thrown away, it is not stored."
            />

            <section className={`rise ${CARD}`} style={stagger(1)}>
                <form onSubmit={check} className="flex max-w-2xl flex-col gap-4">
                    <label
                        onDragOver={(e) => {
                            e.preventDefault();
                            setDragging(true);
                        }}
                        onDragLeave={() => setDragging(false)}
                        onDrop={(e) => {
                            e.preventDefault();
                            setDragging(false);
                            pick(e.dataTransfer.files?.[0] ?? null);
                        }}
                        className={`flex cursor-pointer flex-col items-center gap-3 rounded-[2rem] border border-dashed px-6 py-10 text-center transition duration-300 ${EASE} focus-within:border-zinc-900 focus-within:ring-4 focus-within:ring-zinc-900/10 ${
                            dragging ? 'border-zinc-900 bg-zinc-100' : 'border-zinc-300 bg-zinc-50/60 hover:border-zinc-500 hover:bg-zinc-50'
                        }`}
                    >
                        <span className="grid h-12 w-12 place-items-center rounded-full bg-white text-zinc-800 shadow-[0_8px_20px_-8px_rgba(24,24,27,0.2)]">
                            <UploadSimple size={22} />
                        </span>
                        {file ? (
                            <span className="min-w-0 max-w-full">
                                <span className="block truncate text-sm font-medium text-zinc-900">{file.name}</span>
                                <span className="mt-0.5 block font-mono text-xs text-zinc-500">{formatSize(file.size)}</span>
                            </span>
                        ) : (
                            <span className="text-sm text-zinc-600">
                                <span className="font-medium text-zinc-900">Choose a PDF</span> or drop it here
                            </span>
                        )}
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
                        <p className="text-[13px] text-zinc-500">PDF up to 10 MiB.</p>
                    )}
                    {error && <FormAlert>{error}</FormAlert>}
                    <div className="flex flex-wrap items-center gap-3">
                        <button type="submit" disabled={!file || busy} className={BTN_PRIMARY}>
                            {busy ? 'Checking…' : 'Check signatures'}
                        </button>
                        {(file || result) && !busy && (
                            <button type="button" onClick={reset} className={BTN_OUTLINE}>
                                <ArrowClockwise size={16} /> Start over
                            </button>
                        )}
                    </div>
                </form>
            </section>

            {result && (
                <section className={`rise ${CARD}`} style={stagger(2)} aria-live="polite">
                    <p className={SECTION_LABEL}>Result</p>
                    <h2 className="mt-3 break-all text-2xl font-semibold tracking-tight text-zinc-900">{result.name}</h2>
                    {result.sha256 && (
                        <p className="mt-2 break-all font-mono text-xs text-zinc-500">
                            SHA-256 of the whole file: {result.sha256}
                        </p>
                    )}
                    <div className="mt-6">
                        <SignaturePanel result={result.data} />
                    </div>
                </section>
            )}
        </div>
    );
}
