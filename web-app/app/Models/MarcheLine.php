<?php

namespace App\Models;

use Illuminate\Database\Eloquent\Attributes\Fillable;
use Illuminate\Database\Eloquent\Model;

#[Fillable(['code', 'designation', 'unit', 'unit_price'])]
class MarcheLine extends Model
{
    public $timestamps = false;

    protected function casts(): array
    {
        return ['unit_price' => 'decimal:6'];
    }
}
