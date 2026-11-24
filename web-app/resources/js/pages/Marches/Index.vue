<script setup lang="ts">
import { Head, Link } from '@inertiajs/vue3';
import { Building2, ChevronRight, Search } from '@lucide/vue';
import { computed, ref } from 'vue';
import type { Marche } from '@/types/decompte';

const props = defineProps<{ marches: Marche[] }>();
const search = ref('');

defineOptions({
    layout: { breadcrumbs: [{ title: 'Marchés', href: '/marches' }] },
});

const visible = computed(() => {
    const query = search.value.trim().toLocaleLowerCase('fr');

    return props.marches.filter((marche) =>
        (marche.reference + ' ' + marche.name).toLocaleLowerCase('fr').includes(query),
    );
});
</script>

<template>
    <Head title="Marchés" />

    <div class="control-page">
        <header>
            <h1 class="control-title">Marchés</h1>
            <p class="control-description">Consultez les marchés auxquels vous êtes habilité et leurs bordereaux de prix.</p>
        </header>

        <section class="control-card" aria-labelledby="marches-title">
            <div class="control-card-header">
                <h2 id="marches-title" class="control-section-title">Référentiel des marchés</h2>
                <div class="relative w-full sm:w-72">
                    <Search class="pointer-events-none absolute top-3 left-3 size-4 text-muted-foreground" aria-hidden="true" />
                    <input
                        v-model="search"
                        class="control-field pl-9"
                        type="search"
                        placeholder="Référence ou nom"
                        aria-label="Rechercher un marché"
                    />
                </div>
            </div>

            <div v-if="visible.length" class="overflow-x-auto" role="region" tabindex="0" aria-label="Marchés">
                <table class="control-table min-w-[28rem]">
                    <caption class="sr-only">Marchés accessibles</caption>
                    <thead>
                        <tr>
                            <th scope="col">Référence</th>
                            <th scope="col">Marché</th>
                            <th scope="col"><span class="sr-only">Bordereau</span></th>
                        </tr>
                    </thead>
                    <tbody>
                        <tr v-for="marche in visible" :key="marche.id" class="hover:bg-muted/30">
                            <td class="font-mono text-xs text-muted-foreground">{{ marche.reference }}</td>
                            <td class="font-semibold">{{ marche.name }}</td>
                            <td class="text-right">
                                <Link :href="'/marches/' + marche.id" class="control-link inline-flex items-center gap-1 whitespace-nowrap">
                                    Bordereau <ChevronRight class="size-4" aria-hidden="true" />
                                    <span class="sr-only">{{ marche.reference }}</span>
                                </Link>
                            </td>
                        </tr>
                    </tbody>
                </table>
            </div>

            <div v-else class="control-empty">
                <Building2 class="size-7 text-muted-foreground" aria-hidden="true" />
                <p class="text-sm font-medium text-muted-foreground">
                    {{ marches.length ? 'Aucun marché ne correspond à la recherche.' : 'Aucun marché accessible.' }}
                </p>
            </div>
        </section>
    </div>
</template>
