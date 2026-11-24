<?php

namespace App\Http\Controllers;

use App\Models\Marche;
use App\Models\MarcheLine;
use App\Models\MarcheVersion;
use App\Models\User;
use Illuminate\Http\Request;
use Inertia\Inertia;
use Inertia\Response;

class MarcheController
{
    public function index(Request $request): Response
    {
        /** @var User $user */
        $user = $request->user();

        return Inertia::render('Marches/Index', [
            'marches' => Marche::query()->accessibleTo($user)->orderBy('reference')->get()->map->summary(),
        ]);
    }

    public function show(Request $request, Marche $marche): Response
    {
        /** @var User $user */
        $user = $request->user();
        abort_unless(Marche::query()->accessibleTo($user)->whereKey($marche->id)->exists(), 403);

        return Inertia::render('Marches/Show', [
            'marche' => [
                ...$marche->summary(),
                'versions' => $marche->versions()->with('lines')->orderByDesc('effective_on')->orderByDesc('number')
                    ->get()->map(fn (MarcheVersion $version) => [
                        ...$version->only('id', 'number'),
                        'effective_on' => $version->effective_on->toDateString(),
                        'lines' => $version->lines->map(fn (MarcheLine $line) => $line->only('code', 'designation', 'unit', 'unit_price')),
                    ]),
            ],
        ]);
    }
}
