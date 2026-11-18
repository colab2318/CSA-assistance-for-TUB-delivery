import { j, type Inventory } from './api';

export const RESOURCE_GRAPH_QUERY = `Resources
| summarize Quantity = count() by ResourceType = type
| order by Quantity desc
| project ResourceType, Quantity`;

export const RESOURCE_GRAPH_EXPLORER_URL = 'https://portal.azure.com/#view/HubsExtension/ArgQueryBlade';

export interface ResourceGraphInventorySummary {
  resource_count: number;
  resource_type_count: number;
  resource_types: Record<string, number>;
}

export function withResourceGraphInventory(
  inventory: Inventory | null,
  summary: ResourceGraphInventorySummary | null,
): Inventory | null {
  if (!summary) return inventory;
  const resourceTypes = { ...inventory?.resource_types };
  for (const [type, quantity] of Object.entries(summary.resource_types)) {
    // The scopes may overlap, so do not sum counts for the same resource type.
    resourceTypes[type] = Math.max(resourceTypes[type] ?? 0, quantity);
  }
  return {
    tenant_id_hash: inventory?.tenant_id_hash ?? 'offline-resource-graph',
    subscription_count: inventory?.subscription_count ?? 0,
    regions: inventory?.regions ?? {},
    resource_types: resourceTypes,
  };
}

export function uploadResourceGraphInventory(file: File): Promise<ResourceGraphInventorySummary> {
  const form = new FormData();
  form.append('file', file);
  return fetch('/api/inventory/resource-graph/upload', {
    method: 'POST',
    credentials: 'same-origin',
    body: form,
  }).then(j<ResourceGraphInventorySummary>);
}

export function resourceGraphInventoryContext(summary: ResourceGraphInventorySummary): string {
  return [
    'Offline Azure Inventory (Resource Graph aggregate for the selected Azure scope)',
    `Total Azure resources represented: ${summary.resource_count}`,
    `Unique resource types: ${summary.resource_type_count}`,
    'Resource count by type (highest quantity first):',
    JSON.stringify(summary.resource_types, null, 2),
    'This aggregate contains no resource names, IDs, subscriptions, resource groups, locations or tags.',
  ].join('\n');
}

export function withResourceGraphContext(existingContext: string, inventoryContext: string): string {
  if (!inventoryContext) return existingContext;
  return `${existingContext}${existingContext ? '\n\n' : ''}${inventoryContext}`;
}
