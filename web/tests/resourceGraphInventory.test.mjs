import assert from 'node:assert/strict';
import test from 'node:test';
import { createServer } from 'vite';

const server = await createServer({
  configFile: false,
  server: { middlewareMode: true },
});
let withResourceGraphInventory;
try {
  ({ withResourceGraphInventory } = await server.ssrLoadModule('/src/resourceGraphInventory.ts'));
} finally {
  await server.close();
}

test('no resource-only inventory preserves the original inventory unchanged', () => {
  const inventory = {
    tenant_id_hash: 'original-tenant',
    subscription_count: 2,
    resource_types: { 'microsoft.storage/storageaccounts': 47 },
    regions: { eastus: 47 },
  };

  assert.equal(withResourceGraphInventory(inventory, null), inventory);
  assert.equal(withResourceGraphInventory(null, null), null);
});

test('resource-only quantities become inventory input for the existing scorer', () => {
  const summary = {
    resource_count: 172,
    resource_type_count: 2,
    resource_types: {
      'microsoft.compute/virtualmachines': 125,
      'microsoft.storage/storageaccounts': 47,
    },
  };

  assert.deepEqual(withResourceGraphInventory(null, summary), {
    tenant_id_hash: 'offline-resource-graph',
    subscription_count: 0,
    regions: {},
    resource_types: summary.resource_types,
  });
});

test('supplementing existing inventory retains its metadata and avoids double counting', () => {
  const inventory = {
    tenant_id_hash: 'original-tenant',
    subscription_count: 2,
    resource_types: {
      'microsoft.compute/virtualmachines': 10,
      'microsoft.storage/storageaccounts': 50,
    },
    regions: { eastus: 60 },
  };
  const summary = {
    resource_count: 174,
    resource_type_count: 3,
    resource_types: {
      'microsoft.compute/virtualmachines': 125,
      'microsoft.storage/storageaccounts': 47,
      'microsoft.keyvault/vaults': 2,
    },
  };
  const originalInventory = structuredClone(inventory);
  const originalSummary = structuredClone(summary);

  assert.deepEqual(withResourceGraphInventory(inventory, summary), {
    ...inventory,
    resource_types: {
      'microsoft.compute/virtualmachines': 125,
      'microsoft.storage/storageaccounts': 50,
      'microsoft.keyvault/vaults': 2,
    },
  });
  assert.deepEqual(inventory, originalInventory);
  assert.deepEqual(summary, originalSummary);
});
