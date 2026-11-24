<script setup lang="ts">
import { Link } from '@inertiajs/vue3';
import { ChevronRight, FileText } from '@lucide/vue';
import DecompteStatus from '@/components/DecompteStatus.vue';
import { formatDate, formatPeriod } from '@/lib/decompte';
import type { DecompteSummary } from '@/types/decompte';

withDefaults(defineProps<{
    rows: DecompteSummary[];
    emptyMessage?: string;
}>(), {
    emptyMessage: 'Aucun décompte à afficher.',
});
</script>

<template>
    <template v-if="rows.length">
        <ul class="divide-y sm:hidden" aria-label="Liste des décomptes">
            <li v-for="row in rows" :key="row.id">
                <Link :href="'/decomptes/' + row.id" class="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-2.5 px-4 py-3.5 hover:bg-muted/30">
                    <span class="min-w-0 space-y-1">
                        <span class="control-link block text-sm">
                            {{ row.marche.reference }} <span class="font-normal text-muted-foreground">· V{{ row.version }}</span>
                        </span>
                        <span class="block truncate text-xs text-muted-foreground" :title="row.file_name">{{ row.file_name }}</span>
                    </span>
                    <span class="grid justify-items-end gap-1">
                        <DecompteStatus :status="row.status" />
                        <span class="text-xs text-muted-foreground capitalize">{{ formatPeriod(row.period) }}</span>
                    </span>
                </Link>
            </li>
        </ul>
        <div class="hidden overflow-x-auto sm:block" role="region" aria-label="Liste des décomptes" tabindex="0">
            <table class="control-table min-w-[39rem]">
                <caption class="sr-only">Liste des décomptes</caption>
                <thead>
                    <tr>
                        <th scope="col">Dossier</th>
                        <th scope="col">Période</th>
                        <th scope="col">Statut</th>
                        <th scope="col">Dépôt</th>
                        <th scope="col"><span class="sr-only">Ouvrir</span></th>
                    </tr>
                </thead>
                <tbody>
                    <tr v-for="row in rows" :key="row.id" class="hover:bg-muted/25">
                        <td class="max-w-64">
                            <Link :href="'/decomptes/' + row.id" class="control-link">
                                {{ row.marche.reference }} <span class="font-normal text-muted-foreground">· V{{ row.version }}</span>
                            </Link>
                            <div class="mt-1 truncate text-xs text-muted-foreground" :title="row.file_name">
                                {{ row.file_name }}
                            </div>
                        </td>
                        <td class="whitespace-nowrap capitalize">{{ formatPeriod(row.period) }}</td>
                        <td><DecompteStatus :status="row.status" /></td>
                        <td class="whitespace-nowrap text-muted-foreground">{{ formatDate(row.created_at) }}</td>
                        <td class="text-right">
                            <Link :href="'/decomptes/' + row.id" class="control-link inline-flex p-2" :aria-label="'Ouvrir le dossier ' + row.marche.reference + ' version ' + row.version">
                                <ChevronRight class="size-4" aria-hidden="true" />
                            </Link>
                        </td>
                    </tr>
                </tbody>
            </table>
        </div>
    </template>
    <div v-else class="control-empty">
        <div class="grid size-11 place-items-center rounded-xl bg-muted text-muted-foreground">
            <FileText class="size-5" aria-hidden="true" />
        </div>
        <p class="text-sm font-medium text-muted-foreground">{{ emptyMessage }}</p>
    </div>
</template>
