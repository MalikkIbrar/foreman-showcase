import { test, expect } from '@playwright/test';

test('task completion shows green checkmark', async ({ page }) => {
  // Create a session via API
  const response = await page.request.post('http://localhost:8000/api/sessions', {
    headers: { 'Content-Type': 'application/json' },
    data: { description: 'Create a simple hello.py file that prints Hello World' }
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
  await page.waitForTimeout(2000);
  
  // Wait for at least one task to complete (green checkmark)
  // The completed task should have a CheckCircle2 icon with text-success class
  console.log('Waiting for task completion...');
  
  let completed = false;
  for (let i = 0; i < 60; i++) {
    // Check if any task has completed status
    const taskElements = await page.locator('[class*="text-success"]').count();
    
    if (taskElements > 0) {
      console.log('Found completed task with green checkmark!');
      completed = true;
      break;
    }
    
    await page.waitForTimeout(2000);
  }
  
  expect(completed).toBe(true);
  
  // Take screenshot of the Task Graph panel
  const taskPanel = page.locator('text="Task Graph"').locator('..');
  await taskPanel.screenshot({ path: 'task_completion_green.png' });
  
  console.log('Screenshot saved: task_completion_green.png');
});
