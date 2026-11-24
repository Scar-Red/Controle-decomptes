<?php

namespace App\Console\Commands;

use App\Models\Marche;
use Illuminate\Console\Command;
use Illuminate\Database\UniqueConstraintViolationException;
use Illuminate\Support\Facades\DB;
use Illuminate\Support\Facades\Validator;
use Illuminate\Support\Str;
use JsonException;
use Normalizer;

class ImportReferentiel extends Command
{
    protected $signature = 'controle:referentiel {file : Fichier JSON local ou - pour l’entrée standard}';

    protected $description = 'Importe une nouvelle version de bordereau fournie par le référentiel source.';

    public function handle(): int
    {
        $file = (string) $this->argument('file');
        $limit = 5 * 1024 * 1024;
        $content = match (true) {
            $file === '-' => stream_get_contents(STDIN, $limit + 1),
            is_file($file) && is_readable($file) => file_get_contents($file, length: $limit + 1),
            default => false,
        };

        if ($content === false || strlen($content) > $limit) {
            $this->error('Fournissez un fichier JSON lisible de 5 Mio au maximum.');

            return self::INVALID;
        }

        try {
            $payload = json_decode($content, true, 32, JSON_THROW_ON_ERROR);
        } catch (JsonException) {
            $this->error('Le document doit être un JSON valide.');

            return self::INVALID;
        }

        $validator = Validator::make(is_array($payload) ? $payload : [], [
            'reference' => ['required', 'string', 'max:64'],
            'name' => ['required', 'string', 'max:255'],
            'number' => ['required', 'integer', 'between:1,2147483647'],
            'effective_on' => ['required', 'date_format:Y-m-d', 'after_or_equal:1753-01-01'],
            'lines' => ['required', 'array', 'list', 'max:10000'],
            'lines.*' => ['required', 'array:code,designation,unit,unit_price'],
            'lines.*.code' => ['required', 'string', 'max:64'],
            'lines.*.designation' => ['required', 'string', 'max:512'],
            'lines.*.unit' => ['required', 'string', 'max:50'],
            'lines.*.unit_price' => ['required', 'string', 'regex:/\A[0-9]{1,12}(?:\.[0-9]{1,6})?\z/'],
        ]);

        if ($validator->fails()) {
            $this->error('Bordereau invalide. Champs à vérifier : '.implode(', ', array_slice($validator->errors()->keys(), 0, 10)).'.');

            return self::INVALID;
        }

        $data = $validator->validated();
        $lines = [];
        foreach ($data['lines'] as $line) {
            $code = Normalizer::normalize(mb_strtoupper(Str::trim($line['code'])), Normalizer::FORM_C);
            if ($code === false || $code === '' || mb_strlen($code) > 64 || isset($lines[$code])) {
                $this->error('Le bordereau contient un code vide, trop long ou répété après normalisation.');

                return self::INVALID;
            }
            $lines[$code] = array_replace($line, ['code' => $code]);
        }

        try {
            DB::transaction(function () use ($data, $lines): void {
                $marche = Marche::query()->firstOrCreate(
                    ['reference' => trim($data['reference'])],
                    ['name' => trim($data['name'])],
                );
                Marche::query()->whereKey($marche->getKey())->lockForUpdate()->firstOrFail();
                $version = $marche->versions()->create([
                    'number' => $data['number'],
                    'effective_on' => $data['effective_on'],
                ]);
                $version->lines()->createMany(array_values($lines));
            }, attempts: 3);
        } catch (UniqueConstraintViolationException) {
            $this->error('Cette version existe déjà ou des codes se confondent dans le référentiel.');

            return self::FAILURE;
        }

        $this->info('Bordereau importé.');

        return self::SUCCESS;
    }
}
