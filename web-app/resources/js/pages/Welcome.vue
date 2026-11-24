<script setup lang="ts">
import { Head, Link } from '@inertiajs/vue3';
import { ArrowRight, ClipboardList } from '@lucide/vue';
import { dashboard, login } from '@/routes';
</script>

<template>
    <Head title="Accueil" />

    <main class="grid min-h-svh place-items-center px-4 py-12 sm:px-8">
        <div class="grid w-full max-w-5xl overflow-hidden rounded-3xl border bg-card shadow-sm md:grid-cols-[1.25fr_0.75fr]">
            <section class="flex min-h-80 flex-col justify-center bg-[#132533] px-7 py-12 text-white sm:px-12 md:py-20">
                <div class="mb-6 grid size-12 place-items-center rounded-xl bg-teal-200 text-teal-950">
                    <ClipboardList class="size-6" aria-hidden="true" />
                </div>
                <h1 class="text-4xl font-semibold tracking-tight sm:text-5xl">
                    Contrôle des décomptes
                </h1>
                <p class="mt-4 max-w-md text-sm leading-6 text-slate-200 sm:text-base">
                    Consultez vos marchés, vérifiez les prestations et suivez les décisions de validation.
                </p>
            </section>
            <section class="grid content-center justify-items-start gap-4 p-7 sm:p-10">
                <h2 class="text-xl font-semibold tracking-tight">Accès à la plateforme</h2>
                <Link v-if="$page.props.auth.user" :href="dashboard()" class="control-primary">
                    Ouvrir le tableau de bord <ArrowRight class="size-4" aria-hidden="true" />
                </Link>
                <Link v-else :href="login()" class="control-primary">
                    Se connecter <ArrowRight class="size-4" aria-hidden="true" />
                </Link>
            </section>
        </div>
    </main>
</template>
