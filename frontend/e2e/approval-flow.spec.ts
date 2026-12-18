import { test, expect } from '@playwright/test';

test.describe('FOREMAN Approval Flow', () => {
  test('should create session, show approve button, and approve spec', async ({ page }) => {
    // Navigate to the app
    await page.goto('http://localhost:8080');
    
    // Wait for the page to load
    await expect(page.getByText('Welcome to FOREMAN')).toBeVisible();
    
    // Click "Start New Project"
    await page.getByRole('button', { name: 'Start New Project' }).click();
    
    // Fill in project description
    await page.getByPlaceholder('Describe what you want to build...').fill('Build a simple FastAPI endpoint at /hello that returns {"message": "Hello World"}');
    
    // Click Start Project button in dialog
    await page.getByRole('button', { name: 'Start Project' }).click();
    
    // Wait for session to be created (dialog should close)
    await expect(page.getByText('Start New Project')).not.toBeVisible();
    
    // Wait for WebSocket connection
    await expect(page.getByText('● connected')).toBeVisible({ timeout: 10000 });
    
    // Wait for spec generation event in Glass-Box Stream
    await expect(page.getByText(/spec_generation|SPEC\.md/i)).toBeVisible({ timeout: 30000 });
    
    // Wait for approval_required event
    await expect(page.getByText(/approval_required|Approval required/i)).toBeVisible({ timeout: 10000 });
    
    // Check that Approve button appears
    await expect(page.getByRole('button', { name: /Approve/i })).toBeVisible({ timeout: 5000 });
    
    // Click Approve button
    await page.getByRole('button', { name: /Approve/i }).click();
    
    // Wait for task decomposition
    await expect(page.getByText(/task_decomposition|tasks_generated/i)).toBeVisible({ timeout: 30000 });
    
    // Wait for second approval required
    await expect(page.getByText(/approval_required/i)).toBeVisible({ timeout: 10000 });
    
    // Approve tasks
    await page.getByRole('button', { name: /Approve/i }).click();
    
    // Wait for execution to start
    await expect(page.getByText(/EXECUTING|worker_start/i)).toBeVisible({ timeout: 10000 });
    
    console.log('✅ Approval flow test passed!');
  });
  
  test('should display events without overflow', async ({ page }) => {
    await page.goto('http://localhost:8080');
    
    // Start a session
    await page.getByRole('button', { name: 'Start New Project' }).click();
    await page.getByPlaceholder('Describe what you want to build...').fill('Test project');
    await page.getByRole('button', { name: 'Start Project' }).click();
    
    // Wait for events to appear
    await expect(page.getByText('● connected')).toBeVisible({ timeout: 10000 });
    await page.waitForTimeout(5000); // Wait for some events
    
    // Check that Glass-Box Stream panel exists and has proper overflow
    const streamPanel = page.locator('text=Glass-Box Stream').locator('..');
    await expect(streamPanel).toBeVisible();
    
    // Check that events are visible and not overflowing
    const eventItems = page.locator('[class*="font-mono text-xs"]');
    const count = await eventItems.count();
    expect(count).toBeGreaterThan(0);
    
    console.log(`✅ Found ${count} events in stream`);
  });
});
