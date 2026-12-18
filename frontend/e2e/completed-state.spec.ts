import { test, expect } from '@playwright/test';

test('completed state display', async ({ page }) => {
  // Use the session from the test
  const sessionId = '17c6f769-727d-4261-98f3-d52fddab6eaa';
  
  console.log('Opening completed session:', sessionId);
  
  // Navigate to the session
  await page.goto(`http://localhost:8080/?session=${sessionId}`);
  
  // Wait for page to load
  await page.waitForTimeout(2000);
  
  // Take full page screenshot
  await page.screenshot({ path: 'completed_state_full.png', fullPage: true });
  console.log('Full page screenshot saved: completed_state_full.png');
  
  // Check if Brain Status shows COMPLETED
  const brainStatus = await page.locator('text="Completed"').count();
  console.log(`Found ${brainStatus} "Completed" text(s)`);
  
  // Check task statuses
  const completedTasks = await page.locator('[class*="text-success"]').count();
  console.log(`Found ${completedTasks} completed task(s) with green checkmark`);
  
  expect(brainStatus).toBeGreaterThan(0);
  expect(completedTasks).toBeGreaterThan(0);
});
