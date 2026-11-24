<script setup lang="ts">
import { Head, Link } from '@inertiajs/vue3';
import { ArrowUpRight, FileText } from '@lucide/vue';
import { computed, ref } from 'vue';
import { formatDate, formatDecimal } from '@/lib/decompte';
import type { BordereauLine, BordereauVersion, Marche } from '@/types/decompte';

const props = defineProps<{
    marche: Marche & { versions: Array<BordereauVersion & { lines: BordereauLine[] }> };
}>();

defineOptions({
    layout: { breadcrumbs: [{ title: 'Marchés', href: '/marches' }] },
});

const selectedVersion = ref<number>();
const search = ref('');
const version = computed(() => props.marche.versions.find(
    (item) => item.id === selectedVersion.value,
) ?? props.marche.versions[0]);
const rows = computed(() => {
    const query = search.value.trim().toLocaleLowerCase('fr');

    return (version.value?.lines ?? []).filter((line) =>
        (line.code + ' ' + line.designation).toLocaleLowerCase('fr').includes(query),
    );
});
</script>

<template>
    <Head :title="marche.reference" />

    <div class="control-page">
        <header class="control-header">
            <div>
                <p class="mb-2 font-mono text-xs font-semibold tracking-wide text-muted-foreground">{{ marche.reference }}</p>
                <h1 class="control-title">{{ marche.name }}</h1>
            </div>
            <Link :href="'/decomptes?marche_id=' + marche.id" class="control-secondary">
                Décomptes du marché
                <ArrowUpRight class="size-4" aria-hidden="true" />
            </Link>
        </header>

        <section class="control-card" aria-labelledby="bordereau-title">
            <div class="control-card-header">
                <div>
                    <h2 id="bordereau-title" class="control-section-title">Bordereau de prix</h2>
                    <p v-if="version" class="mt-1 text-sm text-muted-foreground">
                        Applicable à partir du {{ formatDate(version.effective_on) }}
                    </p>
                </div>
                <div v-if="version" class="flex flex-wrap gap-2">
                    <select
                        :value="version.id"
                        class="control-field w-auto"
                        aria-label="Version du bordereau"
                        @change="selectedVersion = Number(($event.target as HTMLSelectElement).value)"
                    >
                        <option v-for="item in marche.versions" :key="item.id" :value="item.id">
                            Version {{ item.number }} · {{ formatDate(item.effective_on) }}
                        </option>
                    </select>
                    <input v-model="search" class="control-field w-full sm:w-52" type="search" placeholder="Code ou désignation" aria-label="Rechercher une prestation" />
                </div>
            </div>

            <div v-if="rows.length" class="overflow-x-auto" role="region" aria-label="Bordereau de prix" tabindex="0">
                <table class="control-table min-w-[30rem]">
                    <caption class="sr-only">Prestations du bordereau</caption>
                    <thead>
                        <tr>
                            <th scope="col">Code</th>
                            <th scope="col">Désignation</th>
                            <th scope="col">Unité</th>
                            <th scope="col" class="text-right">Prix unitaire HT</th>
                        </tr>
                    </thead>
                    <tbody>
                        <tr v-for="line in rows" :key="line.code" class="hover:bg-muted/25">
                            <th scope="row" class="border-t bg-transparent! font-mono">{{ line.code }}</th>
                            <td>{{ line.designation }}</td>
                            <td class="text-muted-foreground">{{ line.unit }}</td>
                            <td class="text-right font-medium tabular-nums">{{ formatDecimal(line.unit_price) }}</td>
                        </tr>
                    </tbody>
                </table>
            </div>
            <div v-else class="control-empty">
                <FileText class="size-7 text-muted-foreground" aria-hidden="true" />
                <p class="text-sm font-medium text-muted-foreground">{{ version ? 'Aucune prestation à afficher.' : 'Aucun bordereau enregistré.' }}</p>
            </div>
        </section>
    </div>
</template>
