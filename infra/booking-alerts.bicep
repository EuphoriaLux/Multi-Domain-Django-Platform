// Two log alerts for event bookings (registration reliability plan, PR 5).
//
// Standalone on purpose: main.bicep does not include it, and both rules are
// created disabled unless `enabled=true` is passed. Deploy by hand:
//
//   az deployment group create -g <resource group> \
//     -f infra/booking-alerts.bicep \
//     -p workspaceName=<log analytics workspace> \
//        appServiceName=<production app service> \
//        actionGroupName=<action group> enabled=true
//
// They read AppServiceConsoleLogs, not App Insights: App Insights is sampled,
// so a single failed email or stuck payment could be dropped from it. Only
// ERROR and above reaches the console (LOGGING in azureproject/production.py).
//
// Enable the second rule only after DJANGO_BOOKING_NOTICE_DISPATCH_URL is set
// on the Function App, or it fires at once: `dispatcherEnabled` is separate.

param location string = resourceGroup().location

@description('Log Analytics workspace that receives the App Service logs')
param workspaceName string

@description('Production App Service name (slots are left out by the query)')
param appServiceName string

@description('Existing action group to notify')
param actionGroupName string

@description('Turn on the "needs a person" rule')
param enabled bool = false

@description('Turn on the "dispatcher stopped" rule')
param dispatcherEnabled bool = false

resource workspace 'Microsoft.OperationalInsights/workspaces@2023-09-01' existing = {
  name: workspaceName
}

resource actionGroup 'Microsoft.Insights/actionGroups@2023-01-01' existing = {
  name: actionGroupName
}

var productionLogs = 'AppServiceConsoleLogs | where _ResourceId endswith "/sites/${toLower(appServiceName)}"'

resource needsPerson 'Microsoft.Insights/scheduledQueryRules@2023-03-15-preview' = {
  name: 'crush-booking-needs-attention'
  location: location
  properties: {
    displayName: 'Crush.lu booking needs attention'
    description: 'A payment case was opened, a booking email failed for good, or the free-seat sweep failed. Open /crush-admin/bookings/attention/.'
    severity: 2
    enabled: enabled
    scopes: [
      workspace.id
    ]
    evaluationFrequency: 'PT15M'
    windowSize: 'PT15M'
    criteria: {
      allOf: [
        {
          query: '${productionLogs} | where ResultDescription contains "[booking_case] opened" or (ResultDescription contains "[booking_notice] " and (ResultDescription contains "failed after" or ResultDescription contains "worker stopped")) or (ResultDescription contains "[free_seat_sweep] " and ResultDescription contains "failed")'
          timeAggregation: 'Count'
          operator: 'GreaterThan'
          threshold: 0
          failingPeriods: {
            numberOfEvaluationPeriods: 1
            minFailingPeriodsToAlert: 1
          }
        }
      ]
    }
    autoMitigate: false
    actions: {
      actionGroups: [
        actionGroup.id
      ]
    }
  }
}

resource dispatcherStopped 'Microsoft.Insights/scheduledQueryRules@2023-03-15-preview' = {
  name: 'crush-booking-dispatch-stopped'
  location: location
  properties: {
    displayName: 'Crush.lu booking dispatcher stopped'
    description: 'No successful booking-notice run for 30 minutes (it runs every 2). Check the BookingNoticeDispatch timer.'
    severity: 2
    enabled: dispatcherEnabled
    scopes: [
      workspace.id
    ]
    evaluationFrequency: 'PT15M'
    windowSize: 'PT30M'
    criteria: {
      allOf: [
        {
          query: '${productionLogs} | where ResultDescription contains "/api/admin/booking-notices/dispatch/" and ResultDescription contains " 202"'
          timeAggregation: 'Count'
          operator: 'LessThan'
          threshold: 1
          failingPeriods: {
            numberOfEvaluationPeriods: 1
            minFailingPeriodsToAlert: 1
          }
        }
      ]
    }
    autoMitigate: true
    actions: {
      actionGroups: [
        actionGroup.id
      ]
    }
  }
}
