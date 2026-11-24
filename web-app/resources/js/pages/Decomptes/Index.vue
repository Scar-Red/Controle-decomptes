<script setup lang="ts">
import { Head, Link, router, usePage } from '@inertiajs/vue3';
import { computed, reactive, watch } from 'vue';
import DecompteTable from '@/components/DecompteTable.vue';
import DecompteUpload from '@/components/DecompteUpload.vue';
import { statusLabels } from '@/lib/decompte';
import type { DecompteStatus, DecompteSummary, Marche } from '@/types/decompte';

type Filters = {
    marche_id?: string | number | null;
    status?: DecompteStatus | null;
};

const props = defineProps<{
    decomptes: {
        data: DecompteSummary[];
        links: Array<{ url: string | null; label: string; active: boolean }>;
    };
    marches: Marche[];
    canDeposit: boolean;
    filters: Filters;
}>();

const page = usePage();
const query = computed(() => new URL(page.url, 'http://localhost').searchParams);
const depositPeriod = computed(() => query.value.get('period') ?? '');
const depositMarche = computed(() => String(props.filters.marche_id ?? ''));

const filters = reactive({ marche_id: '', status: '' });

watch(() => props.filters, (values) => {
    filters.marche_id = String(values.marche_id ?? '');
    filters.status = values.status ?? '';
}, { immediate: true });

defineOptions({
    layout: { breadcrumbs: [{ title: 'Décomptes', href: '/decomptes' }] },
});

function applyFilters() {
    const values = {
        ...(filters.marche_id && { marche_id: filters.marche_id }),
        ...(filters.status && { status: filters.status }),
    };

    router.get('/decomptes', values, { preserveState: true, preserveScroll: true });
}
</script>

<template>
    <Head title="Décomptes" />

    <div class="control-page">
        <header>
            <h1 class="control-title">Décomptes</h1>
            <p class="control-description">Retrouvez les dossiers de contrôle par marché, période et statut.</p>
        </header>

        <div class="grid min-w-0 items-start gap-5" :class="{ 'xl:grid-cols-[minmax(0,1fr)_19rem] 2xl:grid-cols-[minmax(0,1fr)_22rem]': canDeposit }">
            <div v-if="canDeposit" class="row-start-1 min-w-0 xl:col-start-2">
                <DecompteUpload :key="depositMarche + '|' + depositPeriod" :marches="marches" :marche-id="depositMarche" :period="depositPeriod" />
            </div>

            <section class="control-card xl:col-start-1 xl:row-start-1" aria-labelledby="decomptes-title">
                <div class="control-card-header">
                    <h2 id="decomptes-title" class="control-section-title">Dossiers</h2>
                </div>
                <form class="flex flex-wrap items-end gap-3 border-b px-4 py-4 sm:px-6" @submit.prevent="applyFilters">
                    <div class="grid min-w-36 flex-1 gap-1">
                        <label class="control-label" for="filter-marche">Marché</label>
                        <select id="filter-marche" v-model="filters.marche_id" class="control-field">
                            <option value="">Tous les marchés</option>
                            <option v-for="marche in marches" :key="marche.id" :value="String(marche.id)">
                                {{ marche.reference }} · {{ marche.name }}
                            </option>
                        </select>
                    </div>
                    <div class="grid min-w-36 flex-1 gap-1">
                        <label class="control-label" for="filter-status">Statut</label>
                        <select id="filter-status" v-model="filters.status" class="control-field">
                            <option value="">Tous les statuts</option>
                            <option v-for="(label, code) in statusLabels" :key="code" :value="code">{{ label }}</option>
                        </select>
                    </div>
                    <button type="submit" class="control-secondary">Filtrer</button>
                </form>
                <DecompteTable :rows="decomptes.data" />
                <nav v-if="decomptes.links.length > 3" class="flex flex-wrap items-center gap-2 border-t p-4" aria-label="Pages des décomptes">
                    <template v-for="(link, index) in decomptes.links" :key="index">
                        <Link v-if="link.url" :href="link.url" class="control-secondary" :aria-current="link.active ? 'page' : undefined">
                            {{ index === 0 ? 'Précédente' : index === decomptes.links.length - 1 ? 'Suivante' : link.label }}
                        </Link>
                        <span v-else-if="index > 0 && index < decomptes.links.length - 1" class="p-2 text-muted-foreground">{{ link.label }}</span>
                    </template>
                </nav>
            </section>
        </div>
    </div>
</template>
