'use client';

import { useState } from 'react';
import FormField, { FormAlert } from '@/components/FormField';
import PasswordInput from '@/components/PasswordInput';
import { BTN_PRIMARY } from '@/components/ui';
import { ApiError, messageFor } from '@/lib/api';
import { signingKey, type SigningKey } from '@/lib/contracts';

/**
 * Makes a signing key. The password is the account password: the server uses it once to lock the
 * new private key. It is cleared from this form as soon as the request ends, and never stored.
 * Used on /signing-key and inside the contract page, where a missing key is offered right away.
 */
export default function SigningKeyForm({
    replacing = false,
    onCreated,
}: {
    /** True when the user already has a key: the button then says it replaces it. */
    replacing?: boolean;
    onCreated: (key: SigningKey) => void;
}) {
    const [password, setPassword] = useState('');
    const [busy, setBusy] = useState(false);
    const [passwordError, setPasswordError] = useState('');
    const [error, setError] = useState('');

    async function submit(e: React.FormEvent) {
        e.preventDefault();
        if (!password || busy) return;
        if (
            replacing &&
            !window.confirm('A new key replaces your current one. Contracts you already signed stay valid. Continue?')
        ) {
            return;
        }
        setBusy(true);
        setPasswordError('');
        setError('');
        try {
            const key = await signingKey.create(password);
            setPassword('');
            onCreated(key);
        } catch (err) {
            if (err instanceof ApiError && err.code === 'INVALID_PASSWORD') {
                setPasswordError(messageFor(err.code, err.message));
            } else {
                setError(err instanceof ApiError ? messageFor(err.code, err.message) : 'The key could not be created. Try again.');
            }
            setPassword('');
        } finally {
            setBusy(false);
        }
    }

    return (
        <form onSubmit={submit} className="grid max-w-xl gap-4">
            <FormField
                label="Your account password"
                error={passwordError}
                hint="It locks the new private key. It is not stored, and TCancy cannot recover it."
            >
                <PasswordInput
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    autoComplete="current-password"
                />
            </FormField>
            {error && <FormAlert>{error}</FormAlert>}
            <button type="submit" disabled={!password || busy} className={`${BTN_PRIMARY} self-start`}>
                {busy ? 'Creating key…' : replacing ? 'Create a new key' : 'Create signing key'}
            </button>
        </form>
    );
}
