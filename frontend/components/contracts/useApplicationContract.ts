'use client';

import { useCallback, useEffect, useState } from 'react';
import { ApiError, messageFor } from '@/lib/api';
import { contracts, type Contract } from '@/lib/contracts';

/**
 * The contract of one application. The backend has no "contract of this application" call, so this
 * reads the user's own list and picks the match: the active one (draft, waiting, completed), or
 * else the most recent closed one, which the page can mention before a new upload.
 */
export function useApplicationContract(applicationId: string) {
    const [contract, setContract] = useState<Contract | null>(null);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');

    const reload = useCallback(async () => {
        setError('');
        try {
            const all = (await contracts.list()).filter((c) => c.application_id === applicationId);
            const active = all.find((c) => c.status === 'draft' || c.status === 'awaiting_applicant' || c.status === 'completed');
            setContract(active ?? all[0] ?? null);
        } catch (e) {
            setError(e instanceof ApiError ? messageFor(e.code, e.message) : 'Could not load the contract.');
        } finally {
            setLoading(false);
        }
    }, [applicationId]);

    useEffect(() => {
        reload();
    }, [reload]);

    return { contract, setContract, loading, error, reload };
}
