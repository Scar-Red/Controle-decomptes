import type { DecompteStatus } from '@/types/decompte';

export const statusLabels: Record<DecompteStatus, string> = {
    RECU: 'Reçu',
    EXTRACTION_EN_COURS: 'Extraction en cours',
    EXTRACTION_ECHOUEE: 'Extraction échouée',
    A_CONTROLER: 'À contrôler',
    A_CORRIGER: 'À corriger',
    BLOQUE: 'Bloqué',
    EN_ALERTE: 'En alerte',
    CONFORME: 'Conforme',
    VALIDE: 'Validé',
    REJETE: 'Rejeté',
};

const dayFormatter = new Intl.DateTimeFormat('fr-FR', {
    dateStyle: 'medium',
    timeZone: 'UTC',
});

const dateTimeFormatter = new Intl.DateTimeFormat('fr-FR', {
    dateStyle: 'short',
    timeStyle: 'short',
});

const monthFormatter = new Intl.DateTimeFormat('fr-FR', {
    month: 'long',
    year: 'numeric',
    timeZone: 'UTC',
});

export function formatPeriod(period: string): string {
    const date = new Date(period.slice(0, 7) + '-01T00:00:00Z');

    return Number.isNaN(date.getTime()) ? period : monthFormatter.format(date);
}

export function formatDate(value: string, withTime = false): string {
    const date = new Date(value);

    return Number.isNaN(date.getTime())
        ? value
        : (withTime ? dateTimeFormatter : dayFormatter).format(date);
}

export function formatDecimal(
    value: string | number | null | undefined,
): string {
    if (value === null || value === undefined || value === '') return '—';

    const text = String(value);
    const parts = /^(-?)(\d+)(?:\.(\d+))?$/.exec(text);

    if (!parts) return text;

    const [, sign, integer, decimal] = parts;
    const grouped = integer.replace(/\B(?=(\d{3})+(?!\d))/g, '\u202f');
    const fraction = decimal?.replace(/0+$/, '');

    return sign + grouped + (fraction ? ',' + fraction : '');
}
