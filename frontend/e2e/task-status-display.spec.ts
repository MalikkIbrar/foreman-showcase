import { test, expect } from '@playwright/test';

test('task status display with multiple tasks', async ({ page }) => {
  // Create a session via API
  const response = await page.request.post('http://localhost:8000/api/sessions', {
    headers: { 'Content-Type': 'application/json' },
    data: { description: 'Create a simple calculator with add, subtract, multiply functions' }
  });
  
  const sessionData = await response.json();
  const sessionId = sessionData.session_id;
  
  console.log('Created session:', sessionId);
  
  // Navigate to the session
  await page.goto(`http://localhost:8080/?session=${sessionId}`);
  
  // Wait for spec approval button
  await page.waitForSelector('text=Approve', { timeout: 30000 });
  console.log('Spec ready for approval');
  
  // Approve spec
  await page.click('text=Approve');
  await page.waitForTimeout(2000);
  
  // Wait for tasks approval button
  await page.waitForSelector('text=Approve', { timeout: 30000 });
  console.log('Tasks ready for approval');
  
  // Approve tasks
  await page.click('text=Approve');
  await page.waitForTimeout(3000);
  
  // Wait for at least one task to complete
  console.log('Waiting for task completion...');
  
  let completedCount = 0;
  for (let i = 0; i < 60; i++) {
    // Count completed tasks (green checkmarks)
    const completedTasks = await page.locator('[class*="text-success"]').count();
    
    if (completedTasks > 0) {
      completedCount = completedTasks;
      console.log(`Found ${completedCount} completed task(s) with green checkmark!`);
      
      // Wait a bit more to see if more tasks complete
      if (i < 30) {
        await page.waitForTimeout(2000);
        continue;
      }
      break;
    }
    
    await page.waitForTimeout(2000);
  }
  
  expect(completedCount).toBeGreaterThan(0);
  
  // Take screenshot of the entire page to show context
  await page.screenshot({ path: 'task_status_full_page.png', fullPage: true });
  console.log('Full page screenshot saved: task_status_full_page.png');
  
  // Take screenshot of just the Task Graph panel
  const taskPanel = page.locator('text="Task Graph"').locator('..');
  await taskPanel.screenshot({ path: 'task_status_panel.png' });
  console.log('Task panel screenshot saved: task_status_panel.png');
  
  // Log task statuses
  const taskItems = await page.locator('[class*="px-4 py-3"]').all();
  console.log(`Total task items found: ${taskItems.length}`);
});
