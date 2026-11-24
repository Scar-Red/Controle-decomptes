<?php

namespace App\Http\Requests;

use App\Models\Decompte;
use Illuminate\Foundation\Http\FormRequest;
use Illuminate\Support\Facades\Gate;

class ReviewDecompteLinesRequest extends FormRequest
{
    private const NUMERIC_FIELDS = [
        'quantity', 'previous_quantity', 'month_quantity', 'cumulative_quantity', 'unit_price', 'amount',
    ];

    public function authorize(): bool
    {
        $decompte = $this->route('decompte');

        return $decompte instanceof Decompte && Gate::allows('update', $decompte);
    }

    protected function prepareForValidation(): void
    {
        $lines = $this->input('lines');

        if (! is_array($lines)) {
            return;
        }

        foreach ($lines as &$line) {
            if (! is_array($line)) {
                continue;
            }

            foreach (self::NUMERIC_FIELDS as $field) {
                if (is_string($line[$field] ?? null) || is_int($line[$field] ?? null) || is_float($line[$field] ?? null)) {
                    $line[$field] = str_replace(',', '.', trim((string) $line[$field]));
                }
            }
        }
        unset($line);

        $this->merge(['lines' => $lines]);
    }

    /** @return array<string, list<string>> */
    public function rules(): array
    {
        $rules = [
            'lines' => ['required', 'array', 'list', 'min:1', 'max:2000'],
            'lines.*' => ['required', 'array:code,designation,unit,quantity,previous_quantity,month_quantity,cumulative_quantity,unit_price,amount'],
            'lines.*.code' => ['required', 'string', 'max:64'],
            'lines.*.designation' => ['nullable', 'string', 'max:512'],
            'lines.*.unit' => ['required', 'string', 'max:50'],
        ];

        foreach (self::NUMERIC_FIELDS as $field) {
            $rules['lines.*.'.$field] = ['required', 'string', 'regex:/^-?\d{1,12}(?:\.\d{1,6})?$/D'];
        }

        return $rules;
    }
}
