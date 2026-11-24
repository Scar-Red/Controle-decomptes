<script setup lang="ts">
import { statusLabels } from '@/lib/decompte';
import type { DecompteStatus } from '@/types/decompte';

defineProps<{ status: DecompteStatus }>();

const tones: Record<DecompteStatus, string> = {
    RECU: 'subtle',
    EXTRACTION_EN_COURS: 'info',
    EXTRACTION_ECHOUEE: 'danger',
    A_CONTROLER: 'info',
    A_CORRIGER: 'warning',
    BLOQUE: 'danger',
    EN_ALERTE: 'warning',
    CONFORME: 'success',
    VALIDE: 'success',
    REJETE: 'danger',
};
</script>

<template>
    <span class="control-badge" :data-tone="tones[status]">
        <span class="size-1.5 rounded-full bg-current" aria-hidden="true"></span>
        {{ statusLabels[status] ?? status }}
    </span>
</template>
