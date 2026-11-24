<script setup lang="ts">
import { useForm } from '@inertiajs/vue3';
import { Pencil, Plus, Save, Trash2 } from '@lucide/vue';
import { ref, watch } from 'vue';
import InputError from '@/components/InputError.vue';
import { formatDecimal } from '@/lib/decompte';
import type { DecompteLine } from '@/types/decompte';

const props = defineProps<{
    decompteId: number;
    lines: DecompteLine[];
    canEdit: boolean;
}>();

const columns: Array<{ key: keyof DecompteLine; label: string; numeric?: boolean }> = [
    { key: 'code', label: 'Code' },
    { key: 'designation', label: 'Désignation' },
    { key: 'unit', label: 'Unité' },
    { key: 'quantity', label: 'Quantité', numeric: true },
    { key: 'previous_quantity', label: 'Qté précédente', numeric: true },
    { key: 'month_quantity', label: 'Qté du mois', numeric: true },
    { key: 'cumulative_quantity', label: 'Qté cumulée', numeric: true },
    { key: 'unit_price', label: 'Prix unitaire HT', numeric: true },
    { key: 'amount', label: 'Montant HT', numeric: true },
];

const form = useForm({ lines: [] as DecompteLine[] });
const editing = ref(false);
const rowKeys = ref<number[]>([]);
let nextKey = 0;

function beginEditing() {
    form.clearErrors();
    form.lines = props.lines.map((line) => ({ ...line }));
    rowKeys.value = form.lines.map(() => nextKey++);
    editing.value = true;
}

function addLine() {
    form.lines.push({
        code: null,
        designation: null,
        unit: null,
        quantity: null,
        previous_quantity: null,
        month_quantity: null,
        cumulative_quantity: null,
        unit_price: null,
        amount: null,
    });
    rowKeys.value.push(nextKey++);
}

function removeLine(index: number) {
    form.lines.splice(index, 1);
    rowKeys.value.splice(index, 1);
    form.clearErrors();
}

function lineError(index: number, field: keyof DecompteLine) {
    return form.errors[`lines.${index}.${field}`];
}

function saveLines() {
    form.transform(({ lines }) => ({
        lines: lines.map((line) => Object.fromEntries(
            columns.map(({ key, numeric }) => {
                const value = line[key]?.trim();
                return [key, numeric ? value?.replace(',', '.') || null : value || null];
            }),
        )),
    })).patch('/decomptes/' + props.decompteId + '/lignes', {
        preserveScroll: true,
        onSuccess: () => { editing.value = false; },
    });
}

watch(() => [props.decompteId, props.canEdit], () => {
    editing.value = false;
    form.clearErrors();
});
</script>

<template>
    <section class="control-card" aria-labelledby="prestations-title">
        <div class="control-card-header">
            <div>
                <h2 id="prestations-title" class="control-section-title">Lignes du décompte</h2>
                <p v-if="editing" class="mt-1 text-xs text-muted-foreground">Vérifiez les valeurs avec le fichier original avant d’enregistrer.</p>
            </div>
            <button v-if="canEdit && !editing" class="control-secondary" type="button" @click="beginEditing">
                <Pencil class="size-4" aria-hidden="true" />
                Vérifier ou corriger
            </button>
        </div>

        <form v-if="editing" @submit.prevent="saveLines">
            <div v-if="form.lines.length" class="overflow-x-auto" role="region" tabindex="0" aria-label="Modifier les prestations">
                <table class="control-table min-w-[66rem] [&_td]:px-2! [&_th]:px-2!">
                    <caption class="sr-only">Lignes extraites à corriger</caption>
                    <thead>
                        <tr>
                            <th scope="col"><span class="sr-only">Ligne</span></th>
                            <th v-for="field in columns" :key="field.key" scope="col">{{ field.label }}</th>
                            <th scope="col"><span class="sr-only">Supprimer</span></th>
                        </tr>
                    </thead>
                    <tbody>
                        <tr v-for="(line, index) in form.lines" :key="rowKeys[index]">
                            <th scope="row" class="border-t bg-transparent! tabular-nums">{{ index + 1 }}</th>
                            <td v-for="field in columns" :key="field.key" class="align-top!">
                                <input
                                    v-model="line[field.key]"
                                    class="control-field min-w-16 px-2! tabular-nums"
                                    :class="{ 'min-w-36': field.key === 'designation' }"
                                    :inputmode="field.numeric ? 'decimal' : undefined"
                                    :aria-label="field.label + ', ligne ' + (index + 1)"
                                    :aria-invalid="Boolean(lineError(index, field.key))"
                                    :required="field.key !== 'designation'"
                                    :maxlength="field.key === 'designation' ? 512 : 64"
                                />
                                <InputError :message="lineError(index, field.key)" />
                            </td>
                            <td>
                                <button class="control-secondary min-h-9 px-2.5! text-rose-700 dark:text-rose-300" type="button" :aria-label="'Supprimer la ligne ' + (index + 1)" @click="removeLine(index)">
                                    <Trash2 class="size-4" aria-hidden="true" />
                                </button>
                            </td>
                        </tr>
                    </tbody>
                </table>
            </div>
            <div class="grid gap-3 border-t px-4 py-4 sm:px-6">
                <InputError :message="form.errors.lines" />
                <div class="flex flex-wrap justify-between gap-3">
                    <button type="button" class="control-secondary" :disabled="form.processing || form.lines.length >= 2000" @click="addLine">
                        <Plus class="size-4" aria-hidden="true" />
                        Ajouter une ligne
                    </button>
                    <div class="flex flex-wrap gap-2">
                        <button type="button" class="control-secondary" :disabled="form.processing" @click="editing = false">Annuler</button>
                        <button type="submit" class="control-primary" :disabled="form.processing || !form.lines.length">
                            <Save class="size-4" aria-hidden="true" />
                            {{ form.processing ? 'Contrôles en cours…' : 'Enregistrer et contrôler' }}
                        </button>
                    </div>
                </div>
            </div>
        </form>

        <div v-else-if="lines.length" class="overflow-x-auto" role="region" tabindex="0" aria-label="Prestations extraites">
            <table class="control-table min-w-[61rem] [&_td]:px-3! [&_th]:px-3!">
                <caption class="sr-only">Prestations extraites du document</caption>
                <thead>
                    <tr>
                        <th scope="col"><span class="sr-only">Ligne</span></th>
                        <th v-for="field in columns" :key="field.key" scope="col" :class="{ 'text-right': field.numeric }">
                            {{ field.label }}
                        </th>
                    </tr>
                </thead>
                <tbody>
                    <tr v-for="(line, index) in lines" :key="index" class="hover:bg-muted/25">
                        <th scope="row" class="border-t bg-transparent! tabular-nums">{{ index + 1 }}</th>
                        <td
                            v-for="field in columns"
                            :key="field.key"
                            :class="{
                                'whitespace-nowrap text-right tabular-nums': field.numeric,
                                'font-mono text-xs': field.key === 'code',
                                'max-w-64 wrap-anywhere': field.key === 'designation',
                            }"
                        >
                            {{ field.numeric ? formatDecimal(line[field.key]) : (line[field.key] || '—') }}
                        </td>
                    </tr>
                </tbody>
            </table>
        </div>

        <div v-else class="control-empty">
            <p class="text-sm font-medium text-muted-foreground">Aucune ligne extraite.</p>
        </div>
    </section>
</template>
