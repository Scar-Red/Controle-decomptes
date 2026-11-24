<?php

use Illuminate\Database\Migrations\Migration;
use Illuminate\Database\Schema\Blueprint;
use Illuminate\Support\Facades\Schema;

return new class extends Migration
{
    public function up(): void
    {
        Schema::table('users', function (Blueprint $table) {
            $table->string('role', 24)->nullable();
        });

        Schema::create('marches', function (Blueprint $table) {
            $table->id();
            $table->string('reference', 64)->unique();
            $table->string('name');
            $table->timestamps();
        });

        Schema::create('marche_user', function (Blueprint $table) {
            $table->foreignId('marche_id')->constrained('marches');
            $table->foreignId('user_id')->constrained()->cascadeOnDelete();
            $table->primary(['marche_id', 'user_id']);
        });

        Schema::create('marche_versions', function (Blueprint $table) {
            $table->id();
            $table->foreignId('marche_id')->constrained('marches');
            $table->unsignedInteger('number');
            $table->date('effective_on');
            $table->timestamps();
            $table->unique(['marche_id', 'number']);
            $table->index(['marche_id', 'effective_on']);
        });

        Schema::create('marche_lines', function (Blueprint $table) {
            $table->id();
            $table->foreignId('marche_version_id')->constrained('marche_versions');
            $table->string('code', 64);
            $table->string('designation', 512);
            $table->string('unit', 64);
            $table->decimal('unit_price', 18, 6);
            $table->unique(['marche_version_id', 'code']);
        });

        Schema::create('decomptes', function (Blueprint $table) {
            $table->id();
            $table->foreignId('marche_id')->constrained('marches');
            $table->foreignId('marche_version_id')->constrained('marche_versions');
            $table->char('period', 7);
            $table->unsignedInteger('version');
            $table->string('status', 24);
            $table->unsignedInteger('extraction_attempt')->default(1);
            $table->string('file_name');
            $table->string('file_path')->unique();
            $table->char('sha256', 64);
            $table->json('lines')->nullable();
            $table->json('issues')->nullable();
            $table->json('anomalies')->nullable();
            $table->timestamp('validated_at')->nullable();
            $table->timestamp('superseded_at')->nullable();
            $table->timestamps();
            $table->unique(['marche_id', 'period', 'version']);
            $table->index(['marche_id', 'period', 'status', 'superseded_at'], 'decomptes_effective_history_idx');
        });

        Schema::create('decompte_events', function (Blueprint $table) {
            $table->id();
            $table->foreignId('decompte_id')->constrained('decomptes');
            $table->unsignedBigInteger('actor_id')->nullable();
            $table->string('actor_name')->nullable();
            $table->string('action', 48);
            $table->text('justification')->nullable();
            $table->json('details')->nullable();
            $table->timestamp('created_at');
            $table->index(['decompte_id', 'id']);
        });
    }

    public function down(): void
    {
        Schema::dropIfExists('decompte_events');
        Schema::dropIfExists('decomptes');
        Schema::dropIfExists('marche_lines');
        Schema::dropIfExists('marche_versions');
        Schema::dropIfExists('marche_user');
        Schema::dropIfExists('marches');
        Schema::table('users', fn (Blueprint $table) => $table->dropColumn('role'));
    }
};
