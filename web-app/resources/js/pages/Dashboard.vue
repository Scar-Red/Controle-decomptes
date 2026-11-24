<script setup lang="ts">
import { Head, Link } from '@inertiajs/vue3';
import { ArrowRight, CheckCircle2, ClipboardList, Clock3, FileUp } from '@lucide/vue';
import { computed } from 'vue';
import DecompteTable from '@/components/DecompteTable.vue';
import type { DecompteSummary } from '@/types/decompte';

const props = defineProps<{
    counts: { all: number; pending: number; validated: number };
    recent: DecompteSummary[];
    canDeposit: boolean;
}>();

defineOptions({
    layout: { breadcrumbs: [{ title: 'Tableau de bord', href: '/dashboard' }] },
});

const stats = computed(() => [
    {
        label: 'Versions déposées',
        value: props.counts.all,
        icon: ClipboardList,
        tone: 'info',
    },
    {
        label: 'À traiter',
        value: props.counts.pending,
        icon: Clock3,
        tone: 'warning',
    },
    {
        label: 'Validés',
        value: props.counts.validated,
        icon: CheckCircle2,
        tone: 'success',
    },
]);
</script>

<template>
    <Head title="Tableau de bord" />

    <div class="control-page">
        <header class="control-header">
            <div>
                <h1 class="control-title">Tableau de bord</h1>
                <p class="control-description">Suivez les dépôts et les décisions de validation par marché.</p>
            </div>
            <Link v-if="canDeposit" href="/decomptes?import=1#depot" class="control-primary">
                <FileUp class="size-4" aria-hidden="true" />
                Nouveau dépôt
            </Link>
        </header>

        <section class="grid grid-cols-3 gap-2 sm:gap-4" aria-label="Indicateurs">
            <article v-for="stat in stats" :key="stat.label" class="control-card grid gap-2 p-2.5 sm:flex sm:items-center sm:gap-4 sm:p-5">
                <div class="control-badge grid size-8 place-items-center rounded-xl p-0 sm:size-11" :data-tone="stat.tone">
                    <component :is="stat.icon" class="size-4 sm:size-5" aria-hidden="true" />
                </div>
                <div>
                    <h2 class="min-h-8 text-xs font-medium text-muted-foreground sm:min-h-0 sm:text-sm">{{ stat.label }}</h2>
                    <p class="text-2xl font-semibold tracking-tight tabular-nums sm:mt-1 sm:text-3xl">{{ stat.value }}</p>
                </div>
            </article>
        </section>

        <section class="control-card">
            <div class="control-card-header">
                <h2 class="control-section-title">Décomptes récents</h2>
                <Link href="/decomptes" class="control-link inline-flex items-center gap-2 text-sm">
                    Tous les décomptes
                    <ArrowRight class="size-4" aria-hidden="true" />
                </Link>
            </div>
            <DecompteTable :rows="recent" empty-message="Vos derniers dépôts apparaîtront ici." />
        </section>
    </div>
</template>
