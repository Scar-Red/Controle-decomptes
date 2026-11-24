<?php

namespace App\Http\Controllers;

use App\Models\Decompte;
use App\Models\User;
use Illuminate\Database\Query\Builder;
use Illuminate\Http\Request;
use Inertia\Inertia;
use Inertia\Response;

class ControleDashboardController
{
    public function __invoke(Request $request): Response
    {
        /** @var User $user */
        $user = $request->user();
        $decomptes = Decompte::query()->accessibleTo($user);
        $pending = (clone $decomptes)
            ->whereNotIn('status', [Decompte::VALIDE, Decompte::REJETE])
            ->whereNotExists(function (Builder $newer): void {
                $newer->selectRaw('1')->from('decomptes as newer')
                    ->whereColumn('newer.marche_id', 'decomptes.marche_id')
                    ->whereColumn('newer.period', 'decomptes.period')
                    ->whereColumn('newer.version', '>', 'decomptes.version');
            });

        return Inertia::render('Dashboard', [
            'counts' => [
                'all' => (clone $decomptes)->count(),
                'pending' => $pending->count(),
                'validated' => (clone $decomptes)->where('status', Decompte::VALIDE)->whereNull('superseded_at')->count(),
            ],
            'recent' => $decomptes->with('marche')->latest('id')->limit(8)->get()->map->summary(),
            'canDeposit' => $user->canDepositDecompte(),
        ]);
    }
}
