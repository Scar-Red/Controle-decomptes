<?php

use App\Http\Controllers\ControleDashboardController;
use App\Http\Controllers\DecompteController;
use App\Http\Controllers\MarcheController;
use Illuminate\Support\Facades\Route;

Route::inertia('/', 'Welcome')->name('home');

Route::middleware(['auth', 'verified'])->group(function () {
    Route::get('dashboard', ControleDashboardController::class)->name('dashboard');
    Route::get('marches', [MarcheController::class, 'index'])->name('marches.index');
    Route::get('marches/{marche}', [MarcheController::class, 'show'])->name('marches.show');

    Route::prefix('decomptes')->name('decomptes.')->controller(DecompteController::class)->group(function () {
        Route::get('/', 'index')->name('index');
        Route::post('/', 'store')->name('store');
        Route::get('{decompte}', 'show')->name('show');
        Route::get('{decompte}/original', 'original')->name('original');
        Route::post('{decompte}/extraire', 'extract')->name('extract');
        Route::patch('{decompte}/lignes', 'review')->name('review');
        Route::post('{decompte}/decision', 'decide')->name('decide');
    });
});

require __DIR__.'/settings.php';
