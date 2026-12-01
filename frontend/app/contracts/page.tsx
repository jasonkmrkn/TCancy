'use client';

import Link from 'next/link';
import { useCallback, useEffect, useState } from 'react';
import { ArrowClockwise, ArrowRight } from '@phosphor-icons/react';
import { stagger } from '@/components/AuthShell';
import { FormAlert } from '@/components/FormField';
import { BTN_OUTLINE, BTN_PRIMARY, PageHeader, PageSkeleton, Pill, SignInNotice } from '@/components/ui';
import { ApiError, messageFor } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import { allowedActions, CONTRACT_STATUS_LABEL, contracts, formatSize, PARTY_LABEL, type Contract } from '@/lib/contracts';

function formatDate(value: string): string {
    return new Date(value).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
}

function ContractRow({ c, index }: { c: Contract; index: number }) {
    const yourTurn = allowedActions(c).sign;
    const closed = c.status === 'rejected' || c.status === 'cancelled';
    return (
        <li
            className="rise rounded-[2rem] border border-zinc-200/70 bg-white p-6 shadow-[0_20px_40px_-15px_rgba(24,24,27,0.06)]"
            style={stagger(Math.min(index + 1, 6))}
        >
            <div className="flex flex-wrap items-start justify-between gap-4">
                <div className="min-w-0">
                    <p className="flex flex-wrap items-center gap-2 text-lg font-semibold tracking-tight text-zinc-900">
                        Employment contract
                        <Pill tone={c.status === 'completed' ? 'solid' : closed ? 'muted' : 'outline'}>{CONTRACT_STATUS_LABEL[c.status]}</Pill>
                        {yourTurn && <Pill tone="solid">Your turn</Pill>}
                    </p>
                    <p className="mt-1 text-sm text-zinc-600">
                        {c.role ? `You are the ${PARTY_LABEL[c.role].toLowerCase()}` : 'Contract'} · PDF {formatSize(c.size)}
                    </p>
                    <p className="mt-1 font-mono text-xs text-zinc-500">Created {formatDate(c.created_at)}</p>
                    {c.signatures.length > 0 && (
                        <p className="mt-2 text-sm text-zinc-600">
                            Signed by {c.signatures.map((s) => `@${s.signer}`).join(' and ')}
                        </p>
                    )}
                </div>
                <Link href={`/contracts/${c.id}`} className={yourTurn ? BTN_PRIMARY : BTN_OUTLINE}>
                    {yourTurn ? 'Review and sign' : 'Open'} <ArrowRight size={16} />
                </Link>
            </div>
        </li>
    );
}

export default function ContractsPage() {
    const { user, loading } = useAuth();
    const [items, setItems] = useState<Contract[] | null>(null);
    const [error, setError] = useState('');
    const active = !!user && user.status === 'active';

    const load = useCallback(async () => {
        setError('');
        try {
            const all = await contracts.list();
            // Contracts that wait for you come first, then the rest as the server sorted them (newest first).
            setItems([...all.filter((c) => allowedActions(c).sign), ...all.filter((c) => !allowedActions(c).sign)]);
        } catch (e) {
            setError(e instanceof ApiError ? messageFor(e.code, e.message) : 'Could not load your contracts.');
        }
    }, []);

    useEffect(() => {
        if (active) load();
    }, [active, load]);

    if (loading) return <PageSkeleton />;
    if (!user) return <SignInNotice title="Contracts">Sign in to see your contracts.</SignInNotice>;
    if (!active) return <SignInNotice title="Contracts">Only active accounts have contracts.</SignInNotice>;

    return (
        <div className="flex flex-col gap-8">
            <PageHeader
                eyebrow="Contracts"
                title="Your contracts"
                subtitle="Employment contracts you sent as a vacancy owner, or received as an accepted applicant."
                action={
                    <button type="button" onClick={load} className={BTN_OUTLINE}>
                        <ArrowClockwise size={16} /> Refresh
                    </button>
                }
            />

            {error && (
                <div className="flex flex-col items-start gap-3">
                    <FormAlert>{error}</FormAlert>
                    <button type="button" onClick={load} className={BTN_OUTLINE}>
                        Try again
                    </button>
                </div>
            )}
            {!items && !error && (
                <ul aria-hidden className="flex animate-pulse flex-col gap-3">
                    {[0, 1].map((i) => (
                        <li key={i} className="h-28 rounded-[2rem] bg-zinc-200/60" />
                    ))}
                </ul>
            )}
            {items && items.length === 0 && (
                <p className="rounded-[2rem] border border-dashed border-zinc-300 px-6 py-10 text-center text-sm text-zinc-500">
                    No contracts yet. When you accept an applicant, upload their contract from the applicants page of your vacancy.
                </p>
            )}
            {items && items.length > 0 && (
                <ul className="flex flex-col gap-3">
                    {items.map((c, i) => (
                        <ContractRow key={c.id} c={c} index={i} />
                    ))}
                </ul>
            )}
        </div>
    );
}
