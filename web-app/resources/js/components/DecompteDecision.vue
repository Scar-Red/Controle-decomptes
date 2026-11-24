<script setup lang="ts">
import { useForm } from '@inertiajs/vue3';
import { Gavel } from '@lucide/vue';
import { computed, watch } from 'vue';
import InputError from '@/components/InputError.vue';
import type { DecompteStatus } from '@/types/decompte';

type Decision = '' | 'valider' | 'rejeter' | 'corriger';

const props = defineProps<{ decompteId: number; status: DecompteStatus }>();
const canApprove = computed(() => ['CONFORME', 'EN_ALERTE'].includes(props.status));

const form = useForm({
    decision: '' as Decision,
    justification: '',
});
const requiresReason = computed(() =>
    Boolean(form.decision) && (form.decision !== 'valider' || props.status === 'EN_ALERTE'),
);

function decide() {
    form.post('/decomptes/' + props.decompteId + '/decision', {
        preserveScroll: true,
        onSuccess: () => { form.reset(); },
    });
}

watch(() => props.decompteId, () => {
    form.reset();
    form.clearErrors();
});

watch(canApprove, (allowed) => {
    if (!allowed && form.decision === 'valider') {
        form.decision = '';
    }
});
</script>

<template>
    <section class="control-card" aria-labelledby="decision-title">
        <div class="control-card-header">
            <h2 id="decision-title" class="control-section-title">Décision</h2>
            <Gavel class="size-5 text-muted-foreground" aria-hidden="true" />
        </div>
        <form class="grid gap-4 p-4 sm:px-6" @submit.prevent="decide">
            <p v-if="status === 'EN_ALERTE'" class="rounded-lg bg-amber-50 p-3 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-100">
                Une validation en présence d’une alerte exige une justification.
            </p>
            <div class="grid gap-1.5">
                <label class="control-label" for="decision">Action</label>
                <select id="decision" v-model="form.decision" class="control-field" :aria-invalid="Boolean(form.errors.decision)" required>
                    <option value="" disabled>Choisir une décision</option>
                    <option v-if="canApprove" value="valider">Valider le décompte</option>
                    <option value="corriger">Demander une correction</option>
                    <option value="rejeter">Rejeter le décompte</option>
                </select>
                <InputError :message="form.errors.decision" />
            </div>
            <div class="grid gap-1.5">
                <label class="control-label" for="justification">
                    Justification
                    <span v-if="!requiresReason" class="font-normal text-muted-foreground">(facultative)</span>
                </label>
                <textarea
                    id="justification"
                    v-model="form.justification"
                    class="control-field min-h-24 resize-y"
                    maxlength="2000"
                    :required="requiresReason"
                    :aria-invalid="Boolean(form.errors.justification)"
                ></textarea>
                <InputError :message="form.errors.justification" />
            </div>
            <button class="control-primary justify-self-start" type="submit" :disabled="!form.decision || form.processing">
                {{ form.processing ? 'Enregistrement…' : 'Enregistrer la décision' }}
            </button>
        </form>
    </section>
</template>
