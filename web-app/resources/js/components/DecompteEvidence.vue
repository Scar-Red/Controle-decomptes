<script setup lang="ts">
import { formatDecimal } from '@/lib/decompte';
import type { Evidence } from '@/types/decompte';

defineProps<{ evidence: Evidence }>();

const labels: Record<string, string> = {
    code: 'Code',
    designation: 'Désignation',
    unit: 'Unité',
    quantity: 'Quantité',
    previous_quantity: 'Quantité précédente',
    month_quantity: 'Quantité du mois',
    cumulative_quantity: 'Quantité cumulée',
    unit_price: 'Prix unitaire HT',
    amount: 'Montant HT',
};
</script>

<template>
    <div class="grid gap-3">
        <dl class="flex flex-wrap gap-x-5 gap-y-1 text-sm">
            <div v-if="evidence.line != null" class="flex gap-1.5">
                <dt class="text-muted-foreground">Prestation</dt>
                <dd class="font-semibold">{{ evidence.line }}</dd>
            </div>
            <div v-if="evidence.page != null" class="flex gap-1.5">
                <dt class="text-muted-foreground">Page</dt>
                <dd class="font-semibold">{{ evidence.page }}</dd>
            </div>
            <div v-if="evidence.worksheet" class="flex gap-1.5">
                <dt class="text-muted-foreground">Feuille</dt>
                <dd class="font-semibold">{{ evidence.worksheet }}</dd>
            </div>
            <div v-if="evidence.row != null" class="flex gap-1.5">
                <dt class="text-muted-foreground">Ligne source</dt>
                <dd class="font-semibold">{{ evidence.row }}</dd>
            </div>
            <div v-if="evidence.difference != null" class="flex gap-1.5">
                <dt class="text-muted-foreground">Écart</dt>
                <dd class="font-semibold tabular-nums">{{ formatDecimal(evidence.difference) }}</dd>
            </div>
        </dl>
        <p v-if="evidence.fields?.length" class="text-sm text-muted-foreground">
            Champs à vérifier
            <span class="font-medium text-foreground">{{ evidence.fields.map((field) => labels[field] ?? field).join(', ') }}</span>
        </p>
        <div v-if="evidence.history?.length" class="overflow-hidden rounded-lg border">
            <table class="control-table">
                <caption class="sr-only">Quantités retenues dans l’historique</caption>
                <thead>
                    <tr>
                        <th scope="col">Décompte antérieur</th>
                        <th scope="col" class="text-right">Quantité</th>
                    </tr>
                </thead>
                <tbody>
                    <tr v-for="(entry, index) in evidence.history" :key="index">
                        <td class="wrap-anywhere">{{ entry.source }}</td>
                        <td class="text-right tabular-nums">{{ formatDecimal(entry.quantity) }}</td>
                    </tr>
                </tbody>
            </table>
        </div>
        <p v-else-if="evidence.history" class="text-sm text-muted-foreground">
            Aucun décompte antérieur retenu.
        </p>
    </div>
</template>
