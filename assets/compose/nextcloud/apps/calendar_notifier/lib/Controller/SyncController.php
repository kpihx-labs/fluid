<?php

declare(strict_types=1);

namespace OCA\CalendarNotifier\Controller;

use OCA\CalendarNotifier\AppInfo\Application;
use OCP\AppFramework\Controller;
use OCP\AppFramework\Http;
use OCP\AppFramework\Http\Attribute\NoAdminRequired;
use OCP\AppFramework\Http\JSONResponse;
use OCP\Http\Client\IClientService;
use OCP\IRequest;

class SyncController extends Controller {
	private const VDIRSYNCER_SYNC_URL = 'http://nextcloud-vdirsyncer:8099/sync';

	public function __construct(
		IRequest $request,
		private IClientService $clientService,
	) {
		parent::__construct(Application::APP_ID, $request);
	}

	#[NoAdminRequired]
	public function trigger(): JSONResponse {
		try {
			$client = $this->clientService->newClient();
			$response = $client->post(self::VDIRSYNCER_SYNC_URL, [
				'timeout' => 90,
				'connect_timeout' => 5,
			]);
			$status = $response->getStatusCode();
			$body = json_decode($response->getBody(), true);
			if (!is_array($body)) {
				$body = ['ok' => $status >= 200 && $status < 300];
			}
			return new JSONResponse(
				$body,
				($body['ok'] ?? false) ? Http::STATUS_OK : Http::STATUS_BAD_GATEWAY
			);
		} catch (\Throwable $e) {
			return new JSONResponse(
				['ok' => false, 'error' => $e->getMessage()],
				Http::STATUS_BAD_GATEWAY
			);
		}
	}
}
