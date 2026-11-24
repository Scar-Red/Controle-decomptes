<script setup lang="ts">
import { CheckCircle2, TriangleAlert } from '@lucide/vue';
import DecompteEvidence from '@/components/DecompteEvidence.vue';
import { formatDecimal } from '@/lib/decompte';
import type { Anomaly } from '@/types/decompte';

defineProps<{ anomalies: Anomaly[]; checked: boolean }>();

const severityLabels: Record<string, { label: string; tone: string }> = {
    ERREUR: { label: 'Erreur', tone: 'danger' },
    BLOCAGE: { label: 'Blocage', tone: 'danger' },
    ALERTE: { label: 'Alerte', tone: 'warning' },
    ECART: { label: 'Écart de calcul', tone: 'warning' },
    REVUE: { label: 'Revue manuelle', tone: 'info' },
};
</script>

<template>
    <section class="control-card" aria-labelledby="controles-title">
        <div class="control-card-header">
            <h2 id="controles-title" class="control-section-title">Rapport de contrôle</h2>
            <span v-if="anomalies.length" class="text-sm text-muted-foreground">
                {{ anomalies.length }} {{ anomalies.length === 1 ? 'constat' : 'constats' }}
            </span>
        </div>

        <ul v-if="anomalies.length" class="divide-y">
            <li v-for="(item, index) in anomalies" :key="index" class="grid gap-3 px-4 py-4 sm:px-6">
                <div class="flex flex-wrap items-center gap-2">
                    <span class="control-badge" :data-tone="severityLabels[item.severity]?.tone">
                        {{ severityLabels[item.severity]?.label ?? item.severity }}
                    </span>
                    <span class="font-mono text-xs text-muted-foreground">{{ item.rule }}</span>
                    <span v-if="item.code" class="font-mono text-xs font-semibold">{{ item.code }}</span>
                </div>
                <p class="text-sm font-semibold">{{ item.message }}</p>
                <dl v-if="item.observed != null || item.expected != null" class="flex flex-wrap gap-x-6 gap-y-2 text-sm">
                    <div>
                        <dt class="text-xs text-muted-foreground">Valeur observée</dt>
                        <dd class="mt-0.5 font-semibold tabular-nums">{{ formatDecimal(item.observed) }}</dd>
                    </div>
                    <div>
                        <dt class="text-xs text-muted-foreground">Valeur attendue</dt>
                        <dd class="mt-0.5 font-semibold tabular-nums">{{ formatDecimal(item.expected) }}</dd>
                    </div>
                </dl>
                <details v-if="item.evidence && Object.keys(item.evidence).length" class="rounded-lg bg-muted/60 p-3">
                    <summary class="cursor-pointer text-sm font-semibold">Détail de la preuve</summary>
                    <DecompteEvidence class="mt-3" :evidence="item.evidence" />
                </details>
            </li>
        </ul>
        <div v-else class="control-empty">
            <CheckCircle2 v-if="checked" class="size-7 text-teal-700 dark:text-teal-300" aria-hidden="true" />
            <TriangleAlert v-else class="size-7 text-muted-foreground" aria-hidden="true" />
            <p class="text-sm font-medium text-muted-foreground">
                {{ checked ? 'Aucun écart détecté par les contrôles.' : 'Aucun résultat de contrôle disponible.' }}
            </p>
        </div>
    </section>
</template>
