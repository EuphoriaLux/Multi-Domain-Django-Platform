param name string
param location string
param resourceToken string
param tags object
@secure()
param databasePassword string
@secure()
param secretKey string

var prefix = '${name}-${resourceToken}'

var pgServerName = '${prefix}-postgres-server'
var databaseSubnetName = 'database-subnet'
var webappSubnetName = 'webapp-subnet'

// Azure Redis Cache (Basic C0) with Private Endpoint
var cacheServerName = '${prefix}-redisCache'
var cacheSubnetName = 'cache-subnet'
var cachePrivateEndpointName = '${prefix}-cache-pvt-endpoint'

resource virtualNetwork 'Microsoft.Network/virtualNetworks@2024-01-01' = {
  name: '${prefix}-vnet'
  location: location
  tags: tags
  properties: {
    addressSpace: {
      addressPrefixes: [
        '10.0.0.0/16'
      ]
    }
    subnets: [
      {
        name: databaseSubnetName
        properties: {
          addressPrefix: '10.0.0.0/24'
          delegations: [
            {
              name: '${prefix}-subnet-delegation'
              properties: {
                serviceName: 'Microsoft.DBforPostgreSQL/flexibleServers'
              }
            }
          ]
        }
      }
      {
        name: webappSubnetName
        properties: {
          addressPrefix: '10.0.1.0/24'
          delegations: [
            {
              name: '${prefix}-subnet-delegation-web'
              properties: {
                serviceName: 'Microsoft.Web/serverFarms'
              }
            }
          ]
        }
      }
      {
        name: cacheSubnetName
        properties: {
          addressPrefix: '10.0.3.0/24'
        }
      }
    ]
  }
  resource databaseSubnet 'subnets' existing = {
    name: databaseSubnetName
  }
  resource webappSubnet 'subnets' existing = {
    name: webappSubnetName
  }
  resource cacheSubnet 'subnets' existing = {
    name: cacheSubnetName
  }
}

resource privateDnsZone 'Microsoft.Network/privateDnsZones@2020-06-01' = {
  name: '${pgServerName}.private.postgres.database.azure.com'
  location: 'global'
  tags: tags
  dependsOn: [
    virtualNetwork
  ]
}

// Private DNS zone for Azure Redis Cache private endpoint
resource privateDnsZoneCache 'Microsoft.Network/privateDnsZones@2020-06-01' = {
  name: 'privatelink.redis.cache.windows.net'
  location: 'global'
  tags: tags
  dependsOn: [
    virtualNetwork
  ]
}

resource privateDnsZoneLink 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2020-06-01' = {
  parent: privateDnsZone
  name: '${pgServerName}-link'
  location: 'global'
  properties: {
    registrationEnabled: false
    virtualNetwork: {
      id: virtualNetwork.id
    }
  }
}

// Link Redis private DNS zone to VNet for name resolution
resource privateDnsZoneLinkCache 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2020-06-01' = {
  parent: privateDnsZoneCache
  name: 'privatelink.redis.cache.windows.net-applink'
  location: 'global'
  properties: {
    registrationEnabled: false
    virtualNetwork: {
      id: virtualNetwork.id
    }
  }
}


// Private endpoint for Redis Cache — keeps traffic inside the VNet
// Resolves alerts #126/#129 (use private endpoints with Azure Cache for Redis)
resource cachePrivateEndpoint 'Microsoft.Network/privateEndpoints@2023-05-01' = {
  name: cachePrivateEndpointName
  location: location
  properties: {
    subnet: {
      id: virtualNetwork::cacheSubnet.id
    }
    privateLinkServiceConnections: [
      {
        name: cachePrivateEndpointName
        properties: {
          privateLinkServiceId: redisCache.id
          groupIds: [
            'redisCache'
          ]
        }
      }
    ]
  }

  resource cachePvtEndpointDnsGroup 'privateDnsZoneGroups' = {
    name: 'cache-pvt-endpoint-dns-group'
    properties: {
      privateDnsZoneConfigs: [
        {
          name: 'privatelink-redis-cache-windows-net'
          properties: {
            privateDnsZoneId: privateDnsZoneCache.id
          }
        }
      ]
    }
  }
}

resource web 'Microsoft.Web/sites@2022-03-01' = {
  name: '${prefix}-app-service'
  location: location
  tags: union(tags, { 'azd-service-name': 'web' })
  kind: 'app,linux'
  properties: {
    serverFarmId: appServicePlan.id
    siteConfig: {
      alwaysOn: true
      linuxFxVersion: 'PYTHON|3.12'
      ftpsState: 'Disabled'
      appCommandLine: 'bash /home/site/wwwroot/startup.sh'
      minTlsVersion: '1.2'
      webSocketsEnabled: true
      // Liveness probe (static 200) — Azure recycles instances that fail it.
      // Deep checks live at /readyz/ (the slot-swap warm-up gate below).
      healthCheckPath: '/healthz/'
    }
    httpsOnly: true
  }
  identity: {
    type: 'SystemAssigned'
  }

  resource webAppSettings 'config' = {
    name: 'appsettings'
    properties: {
      // Oryx disabled — we ship a pre-built antenv.tar.gz extracted by startup.sh
      SCM_DO_BUILD_DURING_DEPLOYMENT: 'false'
      ENABLE_ORYX_BUILD: 'false'
      DISABLE_ORYX_BUILD: 'true'
      SECRET_KEY: secretKey
      // Production domains - marked as slot-sticky via slotConfigNames (won't swap)
      CUSTOM_DOMAINS: 'crush.lu,www.crush.lu,entreprinder.lu,www.entreprinder.lu,vinsdelux.com,www.vinsdelux.com,power-up.lu,www.power-up.lu,powerup.lu,www.powerup.lu,tableau.lu,www.tableau.lu,arborist.lu,www.arborist.lu,delegations.lu,www.delegations.lu'
      ALLOWED_HOSTS_ENV: 'crush.lu,www.crush.lu,entreprinder.lu,www.entreprinder.lu,vinsdelux.com,www.vinsdelux.com,power-up.lu,www.power-up.lu,powerup.lu,www.powerup.lu,tableau.lu,www.tableau.lu,arborist.lu,www.arborist.lu,delegations.lu,www.delegations.lu,${prefix}-app-service.azurewebsites.net'
      // Azure Storage Account Configuration for Media Files (uses Managed Identity - no key needed)
      AZURE_ACCOUNT_NAME: storageAccount.name
      // AZURE_CONTAINER_NAME removed - all models now use platform-specific storage
      // Platform containers: crush-lu-media, crush-lu-private, vinsdelux-media, etc.
      // AZURE_ACCOUNT_KEY removed - using Managed Identity with Storage Blob Data Contributor role
      // Deployment flags - set to false for faster deployments
      // Set INITIAL_DEPLOYMENT=true manually in portal for first deployment only
      DEPLOY_MEDIA_AND_DATA: 'false'
      INITIAL_DEPLOYMENT: 'false'
      // Legacy options (kept for backward compatibility)
      SYNC_MEDIA_TO_AZURE: 'false'
      POPULATE_SAMPLE_DATA: 'false'
      // Azure Redis Cache - production uses DB 0
      AZURE_REDIS_CONNECTIONSTRING: 'rediss://:${redisCache.listKeys().primaryKey}@${redisCache.name}.redis.cache.windows.net:6380/0'

      // Swap safety: startup.sh runs `migrate --no-input` during swap warm-up,
      // so give the container 600s (Azure default 230s aborts migration-heavy
      // warm-ups) and gate the swap on the deep /readyz/ probe (DB, applied
      // migrations, Redis, storage) instead of the default root ping.
      WEBSITES_CONTAINER_START_TIME_LIMIT: '600'
      WEBSITE_SWAP_WARMUP_PING_PATH: '/readyz/'
      WEBSITE_SWAP_WARMUP_PING_STATUSES: '200'

      // =============================================================================
      // WALLET PASS CONFIGURATION (Crush.lu)
      // =============================================================================
      // NOTE: Sensitive values (private keys, passwords) should be added manually
      // in Azure Portal -> App Service -> Configuration -> Application settings
      //
      // Apple Wallet - Add these manually in Azure Portal:
      //   WALLET_APPLE_PASS_TYPE_IDENTIFIER=pass.lu.crush.member
      //   WALLET_APPLE_TEAM_IDENTIFIER=<your-apple-team-id>
      //   WALLET_APPLE_ORGANIZATION_NAME=Crush.lu
      //   WALLET_APPLE_CERT_PATH=/home/site/wwwroot/certs/pass-cert.pem
      //   WALLET_APPLE_KEY_PATH=/home/site/wwwroot/certs/pass-key.pem
      //   WALLET_APPLE_WWDR_CERT_PATH=/home/site/wwwroot/certs/AppleWWDRCA.pem
      //   WALLET_APPLE_KEY_PASSWORD=<your-key-password>
      //   WALLET_APPLE_WEB_SERVICE_URL=https://crush.lu/wallet
      //     ^ PassKit service ROOT, UNVERSIONED. Apple appends its own
      //       "/v1/devices/...", "/v1/passes/..." paths, and the Django routes
      //       live at /wallet/v1/... — so a value ending in /v1 makes every
      //       registration and update request hit /wallet/v1/v1/... and 404.
      //       This setting has highest precedence in resolve_web_service_url,
      //       so a stale "/wallet/v1" value in App Service configuration
      //       overrides the corrected code and silently keeps the flow broken.
      //   PASSKIT_APNS_KEY_ID=<your-apns-key-id>
      //   PASSKIT_APNS_TEAM_ID=<your-apple-team-id>
      //   PASSKIT_APNS_PRIVATE_KEY=<your-apns-private-key>
      //   PASSKIT_APNS_USE_SANDBOX=false
      //
      // Google Wallet - Add these manually in Azure Portal:
      //   WALLET_GOOGLE_ISSUER_ID=<your-google-issuer-id>
      //   WALLET_GOOGLE_CLASS_SUFFIX=crush-member
      //   WALLET_GOOGLE_SERVICE_ACCOUNT_EMAIL=<your-service-account>@<project>.iam.gserviceaccount.com
      //   WALLET_GOOGLE_PRIVATE_KEY=<your-private-key-with-escaped-newlines>
      //   WALLET_GOOGLE_KEY_ID=<optional-key-id>
      // =============================================================================

      // Referral points configuration (safe to include here)
      REFERRAL_POINTS_PER_SIGNUP: '100'
      REFERRAL_POINTS_PER_PROFILE_APPROVED: '50'
    }
  }

  // PostgreSQL Connection String (production database)
  resource webAppConnectionStrings 'config' = {
    name: 'connectionstrings'
    properties: {
      AZURE_POSTGRESQL_CONNECTIONSTRING: {
        value: 'dbname=${pythonAppDatabase.name} host=${postgresServer.name}.postgres.database.azure.com port=5432 sslmode=require user=${postgresServer.properties.administratorLogin} password=${databasePassword}'
        type: 'PostgreSQL'
      }
    }
  }

  resource logs 'config' = {
    name: 'logs'
    properties: {
      applicationLogs: {
        fileSystem: {
          level: 'Verbose'
        }
      }
      detailedErrorMessages: {
        enabled: true
      }
      failedRequestsTracing: {
        enabled: true
      }
      httpLogs: {
        fileSystem: {
          enabled: true
          retentionInDays: 7
          retentionInMb: 100
        }
      }
    }
  }

  resource webappVnetConfig 'networkConfig' = {
    name: 'virtualNetwork'
    properties: {
      subnetResourceId: virtualNetwork::webappSubnet.id
    }
  }

  dependsOn: [ virtualNetwork ]

}

// Staging deployment slot for zero-downtime deployments (included free with Premium tier)
resource stagingSlot 'Microsoft.Web/sites/slots@2023-12-01' = {
  parent: web
  name: 'staging'
  location: location
  tags: union(tags, { 'azd-service-name': 'web-staging' })
  kind: 'app,linux'
  properties: {
    serverFarmId: appServicePlan.id
    siteConfig: {
      alwaysOn: true
      linuxFxVersion: 'PYTHON|3.12'
      ftpsState: 'Disabled'
      appCommandLine: 'bash /home/site/wwwroot/startup.sh'
      minTlsVersion: '1.2'
      webSocketsEnabled: true
      // Same liveness/readiness split as production (see web resource)
      healthCheckPath: '/healthz/'
    }
    httpsOnly: true
  }
  identity: {
    type: 'SystemAssigned'
  }

  resource stagingAppSettings 'config' = {
    name: 'appsettings'
    properties: {
      // Oryx disabled — we ship a pre-built antenv.tar.gz extracted by startup.sh
      SCM_DO_BUILD_DURING_DEPLOYMENT: 'false'
      ENABLE_ORYX_BUILD: 'false'
      DISABLE_ORYX_BUILD: 'true'
      // ISOLATED DATABASE: Uses pythonapp_staging instead of pythonapp to prevent test data affecting production
      SECRET_KEY: secretKey
      // Staging domains (test.*) - marked as slot-sticky via slotConfigNames (won't swap)
      CUSTOM_DOMAINS: 'test.crush.lu,test.entreprinder.lu,test.vinsdelux.com,test.power-up.lu,test.powerup.lu,test.tableau.lu,test.arborist.lu,test.delegations.lu'
      ALLOWED_HOSTS_ENV: 'test.crush.lu,test.entreprinder.lu,test.vinsdelux.com,test.power-up.lu,test.powerup.lu,test.tableau.lu,test.arborist.lu,test.delegations.lu,${prefix}-app-service-staging.azurewebsites.net'
      AZURE_ACCOUNT_NAME: storageAccount.name
      // AZURE_CONTAINER_NAME removed - all models now use platform-specific storage
      // Staging platform containers: crush-lu-media-staging, vinsdelux-media-staging, etc.
      DEPLOY_MEDIA_AND_DATA: 'false'
      INITIAL_DEPLOYMENT: 'false'
      SYNC_MEDIA_TO_AZURE: 'false'
      POPULATE_SAMPLE_DATA: 'false'
      REFERRAL_POINTS_PER_SIGNUP: '100'
      REFERRAL_POINTS_PER_PROFILE_APPROVED: '50'
      // STAGING MODE FLAG: Enables staging-specific behavior (email prefixes, analytics skip, etc.)
      STAGING_MODE: 'true'
      // Azure Redis Cache - staging uses DB 1 (isolated from production DB 0)
      AZURE_REDIS_CONNECTIONSTRING: 'rediss://:${redisCache.listKeys().primaryKey}@${redisCache.name}.redis.cache.windows.net:6380/1'
      // Slot-sticky environment marker (production.py reads it; prod defaults to 'production')
      DJANGO_ENV: 'staging'
      // Swap safety — same values as production (see web resource comment)
      WEBSITES_CONTAINER_START_TIME_LIMIT: '600'
      WEBSITE_SWAP_WARMUP_PING_PATH: '/readyz/'
      WEBSITE_SWAP_WARMUP_PING_STATUSES: '200'
      // NOTE: GA4_CRUSH_LU, GA4_POWERUP, GA4_ARBORIST are intentionally NOT set for staging
      // to prevent test traffic from polluting production analytics
    }
  }

  // PostgreSQL Connection String (staging database - isolated from production)
  resource stagingConnectionStrings 'config' = {
    name: 'connectionstrings'
    properties: {
      AZURE_POSTGRESQL_CONNECTIONSTRING: {
        value: 'dbname=${pythonAppStagingDatabase.name} host=${postgresServer.name}.postgres.database.azure.com port=5432 sslmode=require user=${postgresServer.properties.administratorLogin} password=${databasePassword}'
        type: 'PostgreSQL'
      }
    }
  }
}

// Slot-sticky settings configuration
// These settings won't swap when swapping deployment slots
// This ensures staging and production maintain their own isolated resources
//
// ⚠️ DANGER — A PUT here REPLACES slotConfigNames wholesale; it does not merge.
// Reconciled against the live resource on 2026-09-22 (read-only ARM GET of
// sites/<app>/config/slotConfigNames): live pinned 89 appSettingNames, this
// file listed 28. The list below is now live minus six junk entries that
// pin nothing ('host', 'password', 'port', 'sslmode', 'user' and a copy of
// APPLICATIONINSIGHTS_CONNECTION_STRING with a trailing space — fragments of
// a pasted connection string, unset on both slots). The three ECHO_LU_*
// listing defaults were pinned live on 2026-09-23 (92 names now). The three
// XDT_MicrosoftApplicationInsights_{BaseExtensions,Mode,PreemptSdk} entries
// this file used to carry were dropped: live does not pin them and neither
// slot sets them.
//
// Aligning this list does NOT make resources.bicep safe to deploy: the
// webAppSettings / stagingAppSettings 'config/appsettings' resources above
// are full-replace too, and would wipe every portal-managed setting (secrets,
// feature flags) on both slots. No workflow deploys this file today.
//
// Keep pinning new sticky settings with the CLI, then mirror the name here:
// (--slot-settings both sets the value and marks the name slot-sticky)
//   az webapp config appsettings set -g <rg> -n <app> --slot staging \
//     --slot-settings NAME=value
resource slotConfigNames 'Microsoft.Web/sites/config@2023-12-01' = {
  parent: web
  name: 'slotConfigNames'
  properties: {
    appSettingNames: [
      // Build settings - must stay with each slot to prevent Oryx from rebuilding
      'ENABLE_ORYX_BUILD'
      'SCM_DO_BUILD_DURING_DEPLOYMENT'
      'DISABLE_ORYX_BUILD'
      // Domain settings - each slot has its own domains
      'CUSTOM_DOMAINS'
      'ALLOWED_HOSTS_ENV'
      // AZURE_CONTAINER_NAME removed - platform-specific storage handles isolation
      // Staging mode flag - only set in staging slot
      'STAGING_MODE'
      // Environment marker - staging sets 'staging', production defaults to 'production'
      'DJANGO_ENV'
      // Redis - different DB per slot (production /0, staging /1)
      'AZURE_REDIS_CONNECTIONSTRING'
      // Feature flags + admin API key: values are managed in the Portal (not
      // defined in this file) but MUST stay pinned per slot — a swap must
      // never push staging's flags (e.g. CRUSH_CONNECT_LAUNCHED=true) or its
      // ADMIN_API_KEY into production. These were portal-sticky only until
      // 2026-07 (IaC drift); keep this list in sync with the live resource.
      // NOTE: a non-sticky setting defined on ONE slot only is LOST on swap —
      // it is exchanged for the other slot's (absent) value, so the app falls
      // back to the code default. Every Crush Connect phase flag is pinned
      // here, not just the ones whose values currently differ.
      'ADMIN_API_KEY'
      // Crush Data MCP (read-only analytics API): production slot only. If these
      // swapped, staging would open the API or prod would lose its DB login.
      // Spec: ai-memory-hub/specs/2026-09-25-crush-data-mcp.md
      'ANALYTICS_API_KEY'
      'ANALYTICS_PSEUDONYM_KEY'
      'ANALYTICS_DB_USER'
      'ANALYTICS_DB_PASSWORD'
      'ANALYTICS_ALLOWED_OTHER_DATABASES'
      'CRUSH_CONNECT_LAUNCHED'
      // BETA phase: opens the candidate track while receivers stay tester-gated.
      'CRUSH_CONNECT_CANDIDATE_OPEN'
      // Defaults to True in code. Restoring self-serve Premium at full launch
      // means setting it false on production only — so it has to stick.
      'PREMIUM_REDIRECTS_TO_BETA'
      'HYBRID_COACH_SYSTEM_ENABLED'
      'PRE_SCREENING_ENABLED'
      // "My Crush!" 24h reminder sweep. Sticky for the same reason as the two
      // above: staging enables it to verify, and an unpinned flag is exchanged
      // on swap — either switching reminders on in production before it was
      // signed off, or switching them off after release.
      'CRUSH_LEAD_REMINDERS_ENABLED'
      // Analytics - only production should track GA4
      'GA4_CRUSH_LU'
      'GA4_POWERUP'
      'GA4_ARBORIST'
      // Application Insights settings - production only, never swap to staging
      'APPLICATIONINSIGHTS_CONNECTION_STRING'
      'APPINSIGHTS_PROFILERFEATURE_VERSION'
      'APPINSIGHTS_SNAPSHOTFEATURE_VERSION'
      'ApplicationInsightsAgent_EXTENSION_VERSION'
      'DiagnosticServices_EXTENSION_VERSION'
      'InstrumentationEngine_EXTENSION_VERSION'
      'SnapshotDebugger_EXTENSION_VERSION'
      'APPINSIGHTS_INSTRUMENTATIONKEY'
      'APPLICATIONINSIGHTS_CONFIGURATION_CONTENT'
      'XDT_MicrosoftApplicationInsightsJava'
      'XDT_MicrosoftApplicationInsights_NodeJS'
      // Telemetry - staging samples 1.0, production 0.1
      'TELEMETRY_SAMPLING_RATE'
      'ENABLE_LIVE_METRICS'
      'OTEL_SERVICE_NAME'
      // Build / runtime switches that differ per slot
      'ORYX_DISABLE_OUTPUT_TAR_FILE'
      'ORYX_DISABLE_PIP_CACHE'
      'DISABLE_COLLECSTATIC'
      'DJANGO_DEBUG'
      'FLASK_DEBUG'
      // Database (legacy name, unset on both slots; the real pin is the
      // pythonappConnection connection string below)
      'AZURE_POSTGRESQL_CONNECTIONSTRING'
      // Storage - each slot has its own containers (staging: *-staging)
      'AZURE_CONTAINER_NAME'
      'AZURE_PRIVATE_CONTAINER_NAME'
      'AZURE_CRUSH_MEDIA_CONTAINER'
      'AZURE_CRUSH_PRIVATE_CONTAINER'
      'AZURE_ENTREPRINDER_MEDIA_CONTAINER'
      'AZURE_POWERUP_MEDIA_CONTAINER'
      'AZURE_SHARED_MEDIA_CONTAINER'
      'AZURE_VINSDELUX_MEDIA_CONTAINER'
      'AZURE_CDN_DOMAIN'
      // More per-slot feature flags (see the phase-flag note above)
      'CRUSH_CACHE_ENABLED'
      'CRUSH_EVENT_LOBBY_ENABLED'
      'OUTLOOK_CONTACT_SYNC_ENABLED'
      'ECHO_LU_SYNC_ENABLED'
      // Native-app flags: unset on both slots today, pinned ahead of use so
      // the first per-slot value cannot ride a swap.
      'IOS_NATIVE_COMMERCE_ENABLED'
      'IOS_NATIVE_CACHE_ENABLED'
      'ANDROID_NATIVE_COMMERCE_ENABLED'
      'IOS_APNS_USE_SANDBOX'
      // Separate TestFlight and App Store signing keys. TestFlight also
      // uses production APNs, with a different app topic.
      'IOS_APNS_KEY_ID'
      'IOS_APNS_PRIVATE_KEY_BASE64'
      'IOS_TESTFLIGHT_APNS_KEY_ID'
      'IOS_TESTFLIGHT_APNS_PRIVATE_KEY_BASE64'
      // echo.lu listing defaults. Staging sets all three (to non-default
      // values, incl. a 'draft' create status) and production sets none;
      // unpinned, a swap would move staging's values into production while
      // ECHO_LU_SYNC_ENABLED stays on there. Pinned live 2026-09-23.
      'ECHO_LU_CREATE_STATUS'
      'ECHO_LU_DEFAULT_AUDIENCES'
      'ECHO_LU_DEFAULT_FORMATS'
      // Credentials that differ per slot or exist on one slot only
      'SUMUP_API_KEY'
      'SUMUP_MERCHANT_CODE'
      // A staging test_ key must never swap into production (live_ key).
      'MOLLIE_API_KEY'
      // Premium through Mollie. Absent means off, so the risk is staging
      // turning it on to test with a test_ key and swapping True into
      // production, where the key is live.
      // Pin with: az webapp config appsettings set ... --slot-settings MOLLIE_PREMIUM_ENABLED=False
      'MOLLIE_PREMIUM_ENABLED'
      'MOLLIE_PREMIUM_METHOD'
      // Payment pause (#1272). Absent means True (payments on), so an unpinned
      // False on one slot would swap away and silently reopen card payments.
      // Pin with: az webapp config appsettings set ... --slot-settings ONLINE_PAYMENTS_ENABLED=False
      'ONLINE_PAYMENTS_ENABLED'
      // Eventbrite seat sync. Set on production only; unpinned, the first swap
      // would carry the token and flag to staging and leave production off.
      // (Staging is refused anyway by EVENTBRITE_SYNC_ALLOWED / DJANGO_ENV.)
      // Pin with: az webapp config appsettings set ... --slot-settings EVENTBRITE_SYNC_ENABLED=true
      'EVENTBRITE_API_TOKEN'
      'EVENTBRITE_SYNC_ENABLED'
      // Event guests switch (#1278). Absent means False (guests off), so the
      // risk runs the other way: staging turning it on to verify a rebuilt,
      // capacity-aware guest feature would swap True into production.
      // Pin with: az webapp config appsettings set ... --slot-settings EVENT_GUESTS_ENABLED=False
      'EVENT_GUESTS_ENABLED'
      // Connect real-person check (coach call -> badge). Both absent means off,
      // so the risk is staging turning one on to verify the flow and swapping
      // True into production before the cohort was reviewed.
      // Pin with: az webapp config appsettings set ... --slot-settings CONNECT_REAL_PERSON_CHECK_ENABLED=False CONNECT_REAL_PERSON_BADGE_VISIBLE=False
      'CONNECT_REAL_PERSON_CHECK_ENABLED'
      'CONNECT_REAL_PERSON_BADGE_VISIBLE'
      // Emails members after a coach claims them. Staging's True must never
      // swap into production, where the coach tooling is already on.
      'CONNECT_REAL_PERSON_CONTACT_REQUEST_ENABLED'
      // January Connect Week admission. Staging's pilot/policy must not swap
      // into production. Defaults are off/False; no existing badge is a grant.
      'CONNECT_VIDEO_VERIFICATION_MODE'
      'CONNECT_WEEK_HUMAN_VERIFICATION_REQUIRED'
      // Pending members may request a coach call to get verified. Pin before
      // setting it on one slot so staging's value never swaps into production.
      'VERIFICATION_COACH_CALL_REQUESTS_ENABLED'
      // Coaching offers on /coaching/. Absent means off; staging turns it on
      // to test, and that True must never swap into production.
      // Pin with: az webapp config appsettings set ... --slot-settings COACHING_OFFERS_ENABLED=False
      'COACHING_OFFERS_ENABLED'
      // In-app video calls (crush_lu/services/turn_credentials.py): the
      // Cloudflare Realtime TURN key id and its API token. A separate key per
      // slot, so staging must never hold production's and a swap must never
      // move one slot's key to the other. Absent means video calls are off.
      // Pin with: az webapp config appsettings set ... --slot-settings CLOUDFLARE_TURN_KEY_ID=<id> CLOUDFLARE_TURN_KEY_API_TOKEN=<token>
      'CLOUDFLARE_TURN_KEY_ID'
      'CLOUDFLARE_TURN_KEY_API_TOKEN'
      // Absent means 'relay' (every call goes through TURN, so neither person
      // learns the other's IP address). Staging may set 'all' to debug a
      // connection; unpinned, a swap would carry that into production.
      // Pin with: az webapp config appsettings set ... --slot-settings VIDEO_CALL_ICE_TRANSPORT_POLICY=relay
      'VIDEO_CALL_ICE_TRANSPORT_POLICY'
      // Coach playground sign-in (crush_lu/services/playground_sso.py): the
      // same value on both slots, pinned so it never moves on a swap and is
      // never confused with SECRET_KEY. Absent means the feature is off.
      // Set production first, then staging (the staging button points at
      // production). Pin with: az webapp config appsettings set ... --slot-settings COACH_PLAYGROUND_SSO_SECRET=<value>
      'COACH_PLAYGROUND_SSO_SECRET'
      'ECHO_LU_API_KEY'
      'SECRET_SYNC_TOKEN'
      'HEALTH_CHECK_SECRET_TOKEN'
      'GOOGLE_INDEXING_KEY_JSON'
      'ANTHROPIC_API_KEY'
      'BUFFER_API_KEY'
      'AZURE_TRANSLATOR_KEY'
      'AZURE_TRANSLATOR_REGION'
      'FB_PIXEL_CRUSH_LU'
      'ANDROID_APP_SHA256_CERT_FINGERPRINTS'
      // Sign in with Apple (unset on both slots today)
      'APPLE_CLIENT_ID'
      'APPLE_KEY_ID'
      'APPLE_PRIVATE_KEY'
      'APPLE_TEAM_ID'
      // WhatsApp (Meta) - per-slot WABA and tokens
      'META_PHONE_NUMBER_ID'
      'META_WABA_ID'
      'META_WHATSAPP_ACCESS_TOKEN'
      'META_WHATSAPP_APP_SECRET'
      'META_WHATSAPP_VERIFY_TOKEN'
      // Coach follow-up template: exists only in the production WABA
      'WHATSAPP_COACH_FOLLOWUP_TEMPLATE'
      'WHATSAPP_COACH_WELCOME_TEMPLATE'
      'WHATSAPP_COACH_DIRECT_SEND'
      // Apple Wallet - per-slot certs and PassKit service root
      'WALLET_APPLE_CERT_BASE64'
      'WALLET_APPLE_KEY_BASE64'
      'WALLET_APPLE_KEY_PASSWORD'
      'WALLET_APPLE_ORGANIZATION_NAME'
      'WALLET_APPLE_PASS_TYPE_IDENTIFIER'
      'WALLET_APPLE_TEAM_IDENTIFIER'
      'WALLET_APPLE_WEB_SERVICE_URL'
      'WALLET_APPLE_WWDR_CERT_BASE64'
    ]
    // CRITICAL: Database isolation - prevents staging database from swapping to production.
    // 'pythonappConnection' is the name both slots use live (prod → pythonapp,
    // staging → pythonapp_staging) and the only name the live resource pins.
    // 'AZURE_POSTGRESQL_CONNECTIONSTRING' does not exist live, but THIS file's
    // own webAppConnectionStrings / stagingConnectionStrings resources define
    // the database under that key — so if this file were ever deployed, it is
    // the name that must be pinned. Keep both; a pin on an absent name is inert.
    connectionStringNames: [
      'pythonappConnection'
      'AZURE_POSTGRESQL_CONNECTIONSTRING'
    ]
  }
}

// Role assignment for staging slot to access Storage via Managed Identity
resource stagingStorageRoleAssignment 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(storageAccount.id, stagingSlot.id, storageBlobDataContributorRoleId)
  scope: storageAccount
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', storageBlobDataContributorRoleId)
    principalId: stagingSlot.identity.principalId
    principalType: 'ServicePrincipal'
  }
}

resource webdiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'AllLogs'
  scope: web
  properties: {
    workspaceId: logAnalyticsWorkspace.id
    logs: [
      {
        category: 'AppServiceConsoleLogs'
        enabled: true
      }
      {
        category: 'AppServiceAppLogs'
        enabled: true
      }
      {
        category: 'AppServiceAuditLogs'
        enabled: true
      }
      {
        category: 'AppServiceIPSecAuditLogs'
        enabled: true
      }
      {
        category: 'AppServicePlatformLogs'
        enabled: true
      }
    ]
    metrics: [
      {
        category: 'AllMetrics'
        enabled: true
      }
    ]
  }
}

resource appServicePlan 'Microsoft.Web/serverfarms@2023-12-01' = {
  name: '${prefix}-service-plan'
  location: location
  tags: tags
  sku: {
    name: 'P0v3'
    tier: 'Premium0V3'
  }
  properties: {
    reserved: true
    zoneRedundant: false
  }
}

resource logAnalyticsWorkspace 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: '${prefix}-workspace'
  location: location
  tags: tags
  properties: {
    retentionInDays: 30
    features: {
      searchVersion: 1
    }
    sku: {
      name: 'PerGB2018'
    }
  }
}

module applicationInsightsResources './appinsights.bicep' = {
  name: 'applicationinsights-resources'
  params: {
    prefix: prefix
    location: location
    tags: tags
    workspaceId: logAnalyticsWorkspace.id
  }
}

resource postgresServer 'Microsoft.DBforPostgreSQL/flexibleServers@2023-06-01-preview' = {
  location: location
  tags: tags
  name: pgServerName
  sku: {
    name: 'Standard_B1ms'
    tier: 'Burstable'
  }
  properties: {
    version: '17'
    administratorLogin: 'postgresadmin'
    administratorLoginPassword: databasePassword
    storage: {
      storageSizeGB: 32  // Start small, can scale UP anytime (but cannot scale down)
    }
    backup: {
      backupRetentionDays: 14
      geoRedundantBackup: 'Enabled'
    }
    network: {
      delegatedSubnetResourceId: virtualNetwork::databaseSubnet.id
      privateDnsZoneArmResourceId: privateDnsZone.id
    }
    highAvailability: {
      mode: 'Disabled'
    }
    maintenanceWindow: {
      customWindow: 'Disabled'
      dayOfWeek: 0
      startHour: 0
      startMinute: 0
    }
  }

  dependsOn: [
    privateDnsZoneLink
  ]
}

resource pythonAppDatabase 'Microsoft.DBforPostgreSQL/flexibleServers/databases@2022-01-20-preview' = {
  parent: postgresServer
  name: 'pythonapp'
}

// Staging database - isolated from production to prevent test data affecting real users
resource pythonAppStagingDatabase 'Microsoft.DBforPostgreSQL/flexibleServers/databases@2022-01-20-preview' = {
  parent: postgresServer
  name: 'pythonapp_staging'
}

// Azure Redis Cache (Basic C0) for Django Channels WebSocket support
// Private endpoint enabled — all traffic stays inside the VNet.
// publicNetworkAccess disabled — no internet-facing access.
// Resolves all 4 code scanning alerts (#126, #127, #128, #129).
resource redisCache 'Microsoft.Cache/redis@2023-04-01' = {
  location: location
  name: cacheServerName
  tags: tags
  properties: {
    sku: {
      capacity: 0
      family: 'C'
      name: 'Basic'
    }
    enableNonSslPort: false
    redisVersion: '6.0'
    minimumTlsVersion: '1.2'
    publicNetworkAccess: 'Disabled'
  }
}    

// Azure Storage Account for Media Files
var storageAccountName = '${toLower('media')}${uniqueString(resourceGroup().id)}' // Use a fixed prefix and uniqueString
// Legacy container variables removed - now using platform-specific containers
// (crush-lu-media, vinsdelux-media, entreprinder-media, etc.)
var storageBlobDataContributorRoleId = 'ba92f5b4-2d11-453d-a403-e96b0029c9fe' // Storage Blob Data Contributor

resource storageAccount 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: storageAccountName
  location: location
  tags: tags
  sku: {
    name: 'Standard_LRS'
  }
  kind: 'StorageV2'
  properties: {
    supportsHttpsTrafficOnly: true
    allowBlobPublicAccess: false
    minimumTlsVersion: 'TLS1_2'
    allowSharedKeyAccess: true // Required during transition to Managed Identity
    networkAcls: {
      defaultAction: 'Deny'
      bypass: 'AzureServices'
    }
  }

  resource blobServices 'blobServices' = {
    name: 'default'
    // Legacy 'media' and 'media-staging' containers removed
    // Platform-specific containers are created manually or via migration scripts
    // Examples: crush-lu-media, crush-lu-private, vinsdelux-media, etc.
  }
}

// Role assignment for App Service to access Storage via Managed Identity
resource storageRoleAssignment 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(storageAccount.id, web.id, storageBlobDataContributorRoleId)
  scope: storageAccount
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', storageBlobDataContributorRoleId)
    principalId: web.identity.principalId
    principalType: 'ServicePrincipal'
  }
}

output WEB_URI string = 'https://${web.properties.defaultHostName}'
output APPLICATIONINSIGHTS_CONNECTION_STRING string = applicationInsightsResources.outputs.APPLICATIONINSIGHTS_CONNECTION_STRING

// Azure Storage Account Outputs
output AZURE_STORAGE_ACCOUNT_NAME string = storageAccount.name
// AZURE_STORAGE_CONTAINER_NAME output removed - platform-specific containers in use
output AZURE_STORAGE_BLOB_ENDPOINT string = storageAccount.properties.primaryEndpoints.blob

var webAppSettingsKeys = map(items(web::webAppSettings.properties), setting => setting.key)
output WEB_APP_SETTINGS array = webAppSettingsKeys
output WEB_APP_LOG_STREAM string = format('https://portal.azure.com/#@/resource{0}/logStream', web.id)
output WEB_APP_SSH string = format('https://{0}.scm.azurewebsites.net/webssh/host', web.name)
output WEB_APP_CONFIG string = format('https://portal.azure.com/#@/resource{0}/configuration', web.id)

// Outputs for Key Vault and Alerts modules
output APP_SERVICE_PRINCIPAL_ID string = web.identity.principalId
output STAGING_SLOT_PRINCIPAL_ID string = stagingSlot.identity.principalId
output APPLICATION_INSIGHTS_ID string = applicationInsightsResources.outputs.APPLICATION_INSIGHTS_ID
