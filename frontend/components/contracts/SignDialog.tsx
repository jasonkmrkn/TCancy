'use client';

import { useEffect, useState } from 'react';
import { FormAlert } from '@/components/FormField';
import PasswordInput from '@/components/PasswordInput';
import { BTN_OUTLINE, BTN_PRIMARY } from '@/components/ui';

/**
 * Asks for the account password and runs `onSubmit` with it. The password lives only in this
 * component: it is cleared after every attempt and when the dialog closes, and it is never
 * logged or kept anywhere else. `onSubmit` returns an error message to show, or null on success.
 */
export default function SignDialog({
    title,
    description,
    confirmLabel,
    onSubmit,
    onClose,
}: {
    title: string;
    description: string;
    confirmLabel: string;
    onSubmit: (password: string) => Promise<string | null>;
    onClose: () => void;
}) {
    const [password, setPassword] = useState('');
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');

    useEffect(() => {
        const onKey = (e: KeyboardEvent) => e.key === 'Escape' && !busy && onClose();
        document.addEventListener('keydown', onKey);
        return () => document.removeEventListener('keydown', onKey);
    }, [busy, onClose]);

    async function submit(e: React.FormEvent) {
        e.preventDefault();
        if (!password || busy) return;
        setBusy(true);
        setError('');
        const message = await onSubmit(password);
        setPassword('');
        setBusy(false);
        if (message) setError(message);
    }

    return (
        <div
            className="fixed inset-0 z-50 grid place-items-center bg-zinc-950/40 p-4"
            onMouseDown={(e) => e.target === e.currentTarget && !busy && onClose()}
        >
            <div role="dialog" aria-modal="true" aria-labelledby="sign-title" className="w-full max-w-md rounded-[2rem] bg-white p-8 shadow-2xl">
                <h2 id="sign-title" className="text-xl font-semibold tracking-tight text-zinc-900">
                    {title}
                </h2>
                <p className="mt-3 text-sm leading-relaxed text-zinc-500">{description}</p>
                <form onSubmit={submit} className="mt-6 flex flex-col gap-4">
                    <label className="flex flex-col gap-2 text-sm">
                        <span className="font-medium text-zinc-900">Account password</span>
                        <PasswordInput
                            autoFocus
                            value={password}
                            onChange={(e) => setPassword(e.target.value)}
                            autoComplete="current-password"
                        />
                    </label>
                    {error && <FormAlert>{error}</FormAlert>}
                    <div className="flex flex-wrap gap-3">
                        <button type="submit" disabled={!password || busy} className={BTN_PRIMARY}>
                            {busy ? 'Signing…' : confirmLabel}
                        </button>
                        <button type="button" onClick={onClose} disabled={busy} className={BTN_OUTLINE}>
                            Cancel
                        </button>
                    </div>
                </form>
            </div>
        </div>
    );
}
