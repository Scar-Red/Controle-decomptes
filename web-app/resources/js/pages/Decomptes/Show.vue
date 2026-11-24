<script setup lang="ts">
import { Head, Link, useForm, usePoll } from '@inertiajs/vue3';
import { ArrowDownToLine, ChevronRight, Clock3, FileUp, LoaderCircle, RotateCw } from '@lucide/vue';
import { computed, watch } from 'vue';
import DecompteAnomalies from '@/components/DecompteAnomalies.vue';
import DecompteDecision from '@/components/DecompteDecision.vue';
import DecompteEvidence from '@/components/DecompteEvidence.vue';
import DecompteLines from '@/components/DecompteLines.vue';
import DecompteStatus from '@/components/DecompteStatus.vue';
import InputError from '@/components/InputError.vue';
import { formatDate, formatPeriod } from '@/lib/decompte';
import type { DecompteDetail } from '@/types/decompte';

const props = defineProps<{
    decompte: DecompteDetail;
    canEdit: boolean;
    canDecide: boolean;
    canDeposit: boolean;
    canRetry: boolean;
}>();

defineOptions({
    layout: { breadcrumbs: [{ title: 'Décomptes', href: '/decomptes' }] },
});

const actions: Record<string, string> = {
    DEPOT: 'Document déposé',
    RELANCE_EXTRACTION: 'Extraction relancée',
    EXTRACTION: 'Extraction terminée',
    ECHEC_EXTRACTION: 'Échec de l’extraction',
    REVUE_LIGNES: 'Lignes vérifiées',
    CONTROLE: 'Contrôles effectués',
    REJET: 'Décompte rejeté',
    DEMANDE_CORRECTION: 'Correction demandée',
    VALIDATION: 'Décompte validé',
};

const processing = computed(() =>
    ['RECU', 'EXTRACTION_EN_COURS'].includes(props.decompte.status),
);
const checked = computed(() =>
    ['CONFORME', 'VALIDE'].includes(props.decompte.status),
);
const title = computed(() => 'Décompte ' + formatPeriod(props.decompte.period));
const depositUrl = computed(() =>
    '/decomptes?import=1&marche_id=' + props.decompte.marche.id
    + '&period=' + encodeURIComponent(props.decompte.period.slice(0, 7)) + '#depot',
);

const poll = usePoll(3000, {
    only: ['decompte', 'canEdit', 'canDecide', 'canDeposit', 'canRetry'],
}, { autoStart: false });
watch(processing, (running) => {
    if (running) poll.start();
    else poll.stop();
}, { immediate: true });

const retry = useForm({ file: null });
function retryExtraction() {
    retry.post('/decomptes/' + props.decompte.id + '/extraire', {
        preserveScroll: true,
    });
}

watch(() => props.decompte.id, () => retry.clearErrors());
</script>

<template>
    <Head :title="title" />

    <div class="control-page">
        <header class="control-header">
            <div>
                <div class="mb-2 flex flex-wrap items-center gap-2 text-sm">
                    <Link :href="'/marches/' + decompte.marche.id" class="control-link">
                        {{ decompte.marche.reference }} · {{ decompte.marche.name }}
                    </Link>
                    <DecompteStatus :status="decompte.status" />
                </div>
                <h1 class="control-title">{{ title }}</h1>
                <p v-if="decompte.superseded_at" class="control-description">
                    Version remplacée le {{ formatDate(decompte.superseded_at, true) }}.
                </p>
            </div>
            <div class="flex flex-wrap gap-2">
                <a :href="'/decomptes/' + decompte.id + '/original'" class="control-secondary">
                    <ArrowDownToLine class="size-4" aria-hidden="true" />
                    Document original
                </a>
                <Link v-if="canDeposit" :href="depositUrl" class="control-primary">
                    <FileUp class="size-4" aria-hidden="true" />
                    Déposer une version
                </Link>
            </div>
        </header>

        <section class="control-card px-4 py-4 sm:px-6" aria-label="Informations du dossier">
            <dl class="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
                <div class="min-w-0">
                    <dt class="text-xs text-muted-foreground">Fichier</dt>
                    <dd class="mt-1 text-sm font-semibold wrap-anywhere">{{ decompte.file_name }}</dd>
                </div>
                <div>
                    <dt class="text-xs text-muted-foreground">Version du décompte</dt>
                    <dd class="mt-1 text-sm font-semibold">Version {{ decompte.version }}</dd>
                </div>
                <div>
                    <dt class="text-xs text-muted-foreground">Bordereau de référence</dt>
                    <dd v-if="decompte.marche_version" class="mt-1 text-sm font-semibold">
                        V{{ decompte.marche_version.number }} · {{ formatDate(decompte.marche_version.effective_on) }}
                    </dd>
                    <dd v-else class="mt-1 text-sm text-muted-foreground">—</dd>
                </div>
                <div>
                    <dt class="text-xs text-muted-foreground">{{ decompte.validated_at ? 'Validé le' : 'Déposé le' }}</dt>
                    <dd class="mt-1 text-sm font-semibold">{{ formatDate(decompte.validated_at ?? decompte.created_at, true) }}</dd>
                </div>
            </dl>
            <details class="mt-4">
                <summary class="cursor-pointer text-xs font-semibold text-muted-foreground">Empreinte SHA-256</summary>
                <p class="mt-2 font-mono text-xs wrap-anywhere">{{ decompte.sha256 }}</p>
            </details>
        </section>

        <div v-if="processing" class="flex items-center gap-2 rounded-xl border border-sky-200 bg-sky-50 px-4 py-3 text-sm font-medium text-sky-900 dark:border-sky-900 dark:bg-sky-950 dark:text-sky-100" role="status">
            <LoaderCircle class="size-4 shrink-0 animate-spin" aria-hidden="true" />
            {{ decompte.status === 'RECU' ? 'En attente du service d’extraction.' : 'Le document est en cours de lecture.' }}
        </div>

        <section v-if="decompte.issues.length || canRetry" class="control-card" aria-labelledby="extraction-title">
            <div class="control-card-header">
                <h2 id="extraction-title" class="control-section-title">Revue de l’extraction</h2>
                <button v-if="canRetry" type="button" class="control-secondary" :disabled="retry.processing" @click="retryExtraction">
                    <RotateCw class="size-4" :class="{ 'animate-spin': retry.processing }" aria-hidden="true" />
                    Relancer l’extraction
                </button>
            </div>
            <InputError v-if="retry.errors.file" class="px-4 pt-3 sm:px-6" :message="retry.errors.file" />
            <ul v-if="decompte.issues.length" class="divide-y">
                <li v-for="(issue, index) in decompte.issues" :key="index" class="grid gap-2 px-4 py-3 text-sm sm:px-6">
                    <p class="font-medium">{{ issue.message ?? 'Donnée à vérifier dans le document original.' }}</p>
                    <DecompteEvidence v-if="issue.evidence" :evidence="issue.evidence" />
                </li>
            </ul>
        </section>

        <DecompteLines :decompte-id="decompte.id" :lines="decompte.lines" :can-edit="canEdit" />

        <div class="grid min-w-0 items-start gap-5 xl:grid-cols-[minmax(0,1fr)_22rem]">
            <DecompteAnomalies :anomalies="decompte.anomalies" :checked="checked" />
            <div class="grid min-w-0 gap-5">
                <DecompteDecision v-if="canDecide" :decompte-id="decompte.id" :status="decompte.status" />
                <section class="control-card" aria-labelledby="versions-title">
                    <div class="control-card-header">
                        <h2 id="versions-title" class="control-section-title">Versions</h2>
                    </div>
                    <ul class="divide-y">
                        <li v-for="item in decompte.versions" :key="item.id">
                            <Link
                                :href="'/decomptes/' + item.id"
                                :aria-current="item.id === decompte.id ? 'page' : undefined"
                                class="flex flex-wrap items-center justify-between gap-2 px-4 py-3 text-sm hover:bg-muted/55 sm:px-6"
                                :class="{ 'bg-muted/50': item.id === decompte.id }"
                            >
                                <span class="font-semibold">Version {{ item.version }}</span>
                                <span class="inline-flex items-center gap-1">
                                    <DecompteStatus :status="item.status" />
                                    <ChevronRight class="size-4 text-muted-foreground" aria-hidden="true" />
                                </span>
                            </Link>
                        </li>
                    </ul>
                </section>
            </div>
        </div>

        <section class="control-card" aria-labelledby="journal-title">
            <div class="control-card-header">
                <h2 id="journal-title" class="control-section-title">Journal du dossier</h2>
                <Clock3 class="size-5 text-muted-foreground" aria-hidden="true" />
            </div>
            <ol v-if="decompte.events.length" class="divide-y">
                <li v-for="event in decompte.events" :key="event.id" class="grid gap-1 px-4 py-3 sm:px-6">
                    <div class="flex flex-wrap items-baseline justify-between gap-2">
                        <p class="text-sm font-semibold">{{ actions[event.action] ?? event.action }}</p>
                        <time class="text-xs text-muted-foreground" :datetime="event.created_at">{{ formatDate(event.created_at, true) }}</time>
                    </div>
                    <p class="text-xs text-muted-foreground">{{ event.actor || 'Système' }}</p>
                    <p v-if="event.justification" class="text-sm wrap-anywhere whitespace-pre-line">{{ event.justification }}</p>
                </li>
            </ol>
            <p v-else class="p-5 text-sm text-muted-foreground">Aucun événement enregistré.</p>
        </section>
    </div>
</template>
