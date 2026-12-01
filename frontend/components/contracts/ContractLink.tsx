'use client';

import Link from 'next/link';
import { ArrowRight } from '@phosphor-icons/react';
import { useApplicationContract } from '@/components/contracts/useApplicationContract';
import { BTN_PRIMARY, Pill } from '@/components/ui';
import { allowedActions, CONTRACT_STATUS_LABEL } from '@/lib/contracts';

/** The applicant's side of an accepted application: is there a contract, and is it their turn? */
export default function ContractLink({ applicationId }: { applicationId: string }) {
    const { contract, loading } = useApplicationContract(applicationId);
    if (loading) return <div aria-hidden className="h-28 animate-pulse rounded-[2.5rem] bg-zinc-200/60" />;

    const turn = contract && allowedActions(contract).sign;
    return (
        <section className="rise rounded-[2.5rem] border border-zinc-200/60 bg-white p-8" aria-label="Employment contract">
            <div className="flex flex-wrap items-center justify-between gap-3">
                <h2 className="text-lg font-semibold tracking-tight text-zinc-900">Employment contract</h2>
                {contract && <Pill tone={contract.status === 'completed' ? 'solid' : 'outline'}>{CONTRACT_STATUS_LABEL[contract.status]}</Pill>}
            </div>
            {!contract || contract.status === 'draft' ? (
                <p className="mt-2 text-sm leading-relaxed text-zinc-500">
                    The vacancy owner has not sent a contract yet. You will find it here when it is ready for your signature.
                </p>
            ) : (
                <>
                    <p className="mt-2 text-sm leading-relaxed text-zinc-500">
                        {turn
                            ? 'The vacancy owner signed. Check their signature, then sign or reject.'
                            : contract.status === 'completed'
                              ? 'Both of you signed.'
                              : 'This contract is closed.'}
                    </p>
                    <Link href={`/contracts/${contract.id}`} className={`${BTN_PRIMARY} mt-5`}>
                        {turn ? 'Review and sign' : 'Open contract'} <ArrowRight size={16} />
                    </Link>
                </>
            )}
        </section>
    );
}
