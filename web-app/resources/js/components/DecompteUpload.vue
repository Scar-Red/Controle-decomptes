<script setup lang="ts">
import { useForm } from '@inertiajs/vue3';
import { FileUp, LoaderCircle } from '@lucide/vue';
import { computed } from 'vue';
import InputError from '@/components/InputError.vue';
import type { Marche } from '@/types/decompte';

const props = defineProps<{
    marches: Marche[];
    marcheId: string;
    period: string;
}>();

const form = useForm({
    marche_id: props.marcheId,
    period: props.period,
    file: null as File | null,
});
const fileTooLarge = computed(() => (form.file?.size ?? 0) > 20 * 1024 * 1024);

function deposit() {
    if (form.file && !fileTooLarge.value) {
        form.post('/decomptes', { forceFormData: true });
    }
}
</script>

<template>
    <section id="depot" class="control-card scroll-mt-4" aria-labelledby="depot-title">
        <div class="control-card-header">
            <div class="flex items-center gap-3">
                <div class="grid size-9 place-items-center rounded-lg bg-teal-50 text-teal-800 dark:bg-teal-950 dark:text-teal-200">
                    <FileUp class="size-4" aria-hidden="true" />
                </div>
                <h2 id="depot-title" class="control-section-title">Nouveau dépôt</h2>
            </div>
        </div>
        <form v-if="marches.length" class="grid gap-4 p-4 sm:p-6" @submit.prevent="deposit">
            <div class="grid gap-1.5">
                <label class="control-label" for="depot-marche">Marché</label>
                <select
                    id="depot-marche"
                    v-model="form.marche_id"
                    class="control-field"
                    :aria-invalid="Boolean(form.errors.marche_id)"
                    required
                >
                    <option value="" disabled>Sélectionner un marché</option>
                    <option v-for="marche in marches" :key="marche.id" :value="String(marche.id)">
                        {{ marche.reference }} · {{ marche.name }}
                    </option>
                </select>
                <InputError :message="form.errors.marche_id" />
            </div>

            <div class="grid gap-1.5">
                <label class="control-label" for="depot-periode">Période du décompte</label>
                <input id="depot-periode" v-model="form.period" class="control-field" type="month" :aria-invalid="Boolean(form.errors.period)" required />
                <InputError :message="form.errors.period" />
            </div>

            <div class="grid gap-1.5">
                <label class="control-label" for="depot-fichier">Document original</label>
                <input
                    id="depot-fichier"
                    class="control-field file:mr-2 file:rounded-md file:bg-muted file:px-2 file:py-1 file:font-semibold"
                    type="file"
                    accept=".pdf,.xlsx"
                    aria-describedby="depot-format"
                    :aria-invalid="Boolean(form.errors.file) || fileTooLarge"
                    required
                    @change="form.file = ($event.target as HTMLInputElement).files?.[0] ?? null"
                />
                <p id="depot-format" class="text-xs text-muted-foreground">PDF ou Excel (.xlsx) · 20 Mo maximum</p>
                <InputError :message="fileTooLarge ? 'Le fichier dépasse 20 Mo.' : form.errors.file" />
            </div>
            <progress
                v-if="form.progress"
                :value="form.progress.percentage"
                max="100"
                class="h-1.5 w-full accent-teal-700"
                aria-label="Progression du dépôt"
            />
            <button type="submit" class="control-primary" :disabled="form.processing || !form.file || fileTooLarge">
                <LoaderCircle v-if="form.processing" class="size-4 animate-spin" aria-hidden="true" />
                {{ form.processing ? 'Dépôt en cours…' : 'Déposer le décompte' }}
            </button>
        </form>
        <p v-else class="p-5 text-sm text-muted-foreground">
            Un marché accessible est nécessaire pour déposer un décompte.
        </p>
    </section>
</template>
