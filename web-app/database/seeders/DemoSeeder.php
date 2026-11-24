<?php

namespace Database\Seeders;

use App\Models\Marche;
use Illuminate\Database\Seeder;
use RuntimeException;

class DemoSeeder extends Seeder
{
    public function run(): void
    {
        if (! app()->environment('local', 'testing')) {
            throw new RuntimeException('Le bordereau de démonstration est réservé aux environnements locaux et de test.');
        }

        $marche = Marche::query()->firstOrCreate(['reference' => 'M-001'], ['name' => 'Marché de démonstration']);

        if ($marche->name !== 'Marché de démonstration') {
            throw new RuntimeException('La référence M-001 est déjà utilisée.');
        }

        $version = $marche->versions()->firstOrCreate(['number' => 1], ['effective_on' => '2026-01-01']);
        $version->lines()->firstOrCreate(['code' => 'A102'], [
            'designation' => 'Terrassement courant', 'unit' => 'm3', 'unit_price' => '250.000000',
        ]);
        $version->lines()->firstOrCreate(['code' => 'B204'], [
            'designation' => 'Fourniture de béton', 'unit' => 'm3', 'unit_price' => '725.000000',
        ]);
    }
}
