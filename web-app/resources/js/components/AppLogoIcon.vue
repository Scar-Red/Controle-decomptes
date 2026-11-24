<script setup lang="ts">
import { FileCheck2 } from '@lucide/vue';
import type { HTMLAttributes } from 'vue';

defineOptions({ inheritAttrs: false });

defineProps<{ className?: HTMLAttributes['class'] }>();
</script>

<template>
    <FileCheck2 :class="className" v-bind="$attrs" />
</template>
