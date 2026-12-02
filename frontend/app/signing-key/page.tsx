'use client';

import { useCallback, useEffect, useState } from 'react';
import { ArrowClockwise, DownloadSimple } from '@phosphor-icons/react';
import { stagger } from '@/components/AuthShell';
import { FormAlert } from '@/components/FormField';
import { SECTION_LABEL } from '@/components/home/Band';
import SigningKeyForm from '@/components/SigningKeyForm';
import { BTN_OUTLINE, CARD, PageHeader, PageSkeleton, Pill, SignInNotice } from '@/components/ui';
import { ApiError, messageFor } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import { saveBlob, signingKey, type SigningKey } from '@/lib/contracts';
import { formatFingerprint } from '@/lib/keys';

function errText(e: unknown, fallback: string): string {
    return e instanceof ApiError ? messageFor(e.code, e.message) : fallback;
}

function formatDate(value: string): string {
    return new Date(value).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
    return (
        <div className="grid gap-1 border-t border-zinc-200 py-4 sm:grid-cols-[10rem_1fr] sm:gap-6">
            <dt className="text-[13px] font-medium text-zinc-900">{label}</dt>
            <dd className="min-w-0 text-sm text-zinc-700">{children}</dd>
        </div>
    );
}

export default function SigningKeyPage() {
    const { user, loading } = useAuth();
    const [key, setKey] = useState<SigningKey | null>(null);
    const [loaded, setLoaded] = useState(false);
    const [error, setError] = useState('');
    const [notice, setNotice] = useState('');
    const [downloading, setDownloading] = useState(false);

    const active = !!user && user.status === 'active';

    const load = useCallback(async () => {
        setError('');
        try {
            setKey(await signingKey.get());
        } catch (e) {
            setError(errText(e, 'Could not load your signing key.'));
        } finally {
            setLoaded(true);
        }
    }, []);

    useEffect(() => {
        if (active) load();
    }, [active, load]);

    async function downloadCertificate() {
        if (!user) return;
        setDownloading(true);
        setError('');
        try {
            saveBlob(await signingKey.certificate(), `tcancy-${user.username}.cer`);
        } catch (e) {
            setError(errText(e, 'The certificate could not be downloaded.'));
        } finally {
            setDownloading(false);
        }
    }

    if (loading) return <PageSkeleton />;
    if (!user) return <SignInNotice title="Signing key">Sign in to manage your signing key.</SignInNotice>;
    if (!active) return <SignInNotice title="Signing key">Only active accounts can sign contracts.</SignInNotice>;

    return (
        <div className="flex flex-col gap-8">
            <PageHeader
                eyebrow="Contract signing"
                title="Your signing key"
                subtitle="A key pair that proves a contract was signed by you. The private half is locked with your account password."
            />

            <section className={`rise ${CARD}`} style={stagger(1)}>
                <div className="flex flex-wrap items-start justify-between gap-3">
                    <div>
                        <p className={SECTION_LABEL}>Current key</p>
                        <h2 className="mt-3 text-2xl font-semibold tracking-tight text-zinc-900">
                            {!loaded ? 'Loading…' : key ? 'Your key is ready' : 'You have no key yet'}
                        </h2>
                    </div>
                    {key && <Pill tone={key.expired ? 'muted' : 'solid'}>{key.expired ? 'Expired' : 'Active'}</Pill>}
                </div>

                {notice && (
                    <p role="status" className="mt-4 rounded-full bg-zinc-100 px-5 py-3 text-sm text-zinc-700">
                        {notice}
                    </p>
                )}
                {error && (
                    <div className="mt-4 flex flex-col items-start gap-3">
                        <FormAlert>{error}</FormAlert>
                        <button type="button" onClick={load} className={BTN_OUTLINE}>
                            <ArrowClockwise size={16} /> Try again
                        </button>
                    </div>
                )}

                {!loaded && !error && <div aria-hidden className="mt-6 h-32 animate-pulse rounded-2xl bg-zinc-200/60" />}

                {loaded && !key && !error && (
                    <p className="mt-4 max-w-[60ch] text-sm leading-relaxed text-zinc-500">
                        You need a key before you can sign a contract. Create one below, it takes a moment.
                    </p>
                )}

                {key && (
                    <dl className="mt-6">
                        <Row label="Fingerprint">
                            <code className="block break-all rounded-2xl bg-zinc-100 px-4 py-3 font-mono text-xs leading-relaxed text-zinc-800">
                                {formatFingerprint(key.fingerprint)}
                            </code>
                            <span className="mt-2 block text-[13px] text-zinc-500">
                                SHA-256 of the public key. Compare it with what a reader shows for your signature.
                            </span>
                        </Row>
                        <Row label="Valid until">
                            {formatDate(key.expires_at)}
                            {key.expired && <span className="ml-2 text-red-700">Expired: create a new key to sign.</span>}
                        </Row>
                        <Row label="Created">{formatDate(key.created_at)}</Row>
                        <Row label="Certificate serial">
                            <span className="font-mono text-xs">{key.cert_serial}</span>
                        </Row>
                        <Row label="Algorithm">{key.algorithm}</Row>
                        <Row label="Certificate">
                            <button type="button" onClick={downloadCertificate} disabled={downloading} className={BTN_OUTLINE}>
                                <DownloadSimple size={16} /> {downloading ? 'Preparing…' : 'Download certificate (.cer)'}
                            </button>
                            <span className="mt-2 block text-[13px] text-zinc-500">
                                Import it into Adobe Reader or Foxit to trust your signatures there. It holds only the public key.
                            </span>
                        </Row>
                    </dl>
                )}
            </section>

            {loaded && !error && (
                <section className={`rise ${CARD}`} style={stagger(2)}>
                    <h2 className="text-xl font-semibold tracking-tight text-zinc-900">{key ? 'Create a new key' : 'Create your key'}</h2>
                    <p className="mt-3 max-w-[60ch] text-sm leading-relaxed text-zinc-500">
                        {key
                            ? 'A new key replaces the current one. Contracts you already signed stay valid.'
                            : 'The key is made on the server and valid for one year.'}{' '}
                        Your password is needed every time you sign, so only you can sign in your name. If you forget it, TCancy cannot
                        reset it and the key cannot be opened.
                    </p>
                    <div className="mt-6">
                        <SigningKeyForm
                            replacing={!!key}
                            onCreated={(k) => {
                                setKey(k);
                                setNotice(key ? 'New signing key created. The old one was revoked.' : 'Signing key created.');
                            }}
                        />
                    </div>
                </section>
            )}
        </div>
    );
}
