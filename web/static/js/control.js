// control.js
// Socket connection
const socket = io();

// Elements
const steeringSlider = document.getElementById('steering-slider');
const brakeSlider = document.getElementById('brake-slider');
const acceleratorSlider = document.getElementById('accelerator-slider');
const speedCap = document.getElementById('speed-cap');

const steeringRubberband = document.getElementById('steering-rubberband');
const brakeRubberband = document.getElementById('brake-rubberband');
const acceleratorRubberband = document.getElementById('accelerator-rubberband');

const steeringValue = document.getElementById('steering-value');
const brakeValue = document.getElementById('brake-value');
const acceleratorValue = document.getElementById('accelerator-value');

const steeringFeedback = document.getElementById('steering-feedback');
const brakeFeedback = document.getElementById('brake-feedback');
const acceleratorFeedback = document.getElementById('accelerator-feedback');
const speedCapFeedback = document.getElementById('speed-cap-feedback');

const connectionStatusIcon = document.getElementById('connection-status-icon');
const connectionText = document.getElementById('connection-text');
const arduinoResponse = document.getElementById('arduino-response');
const emergencyStop = document.getElementById('emergency-stop');

// Safety / driver elements
const driverBadge = document.getElementById('driver-badge');
const takeControlBtn = document.getElementById('take-control-btn');
const estopReset = document.getElementById('estop-reset');
const safetyBanner = document.getElementById('safety-banner');

// IPG controls
const ipgIp = document.getElementById('ipg-ip');
const ipgPort = document.getElementById('ipg-port');
const ipgConnect = document.getElementById('ipg-connect');
const ipgDisconnect = document.getElementById('ipg-disconnect');
const ipgStatus = document.getElementById('ipg-status');
const ipgSimulationStatus = document.getElementById('ipg-simulation-status');
const autonomousMode = document.getElementById('autonomous-mode');

// Simulation controls
const testrunSelect = document.getElementById('testrun-select');
const refreshTestruns = document.getElementById('refresh-testruns');
const startSimulation = document.getElementById('start-simulation');
const stopSimulation = document.getElementById('stop-simulation');

// Arduino controls
const scanArduinos = document.getElementById('scan-arduinos');
const disconnectAllArduinos = document.getElementById('disconnect-all-arduinos');
const arduinoConnections = document.getElementById('arduino-connections');

// Feedback log
const feedbackLog = document.getElementById('feedback-log');

// Command monitor
const commandLog = document.getElementById('command-log');

// Camera elements
const cameraToggle = document.getElementById('camera-toggle');
const detectionToggle = document.getElementById('detection-toggle');
const laneToggle = document.getElementById('lane-toggle');
const ipgCameraToggle = document.getElementById('ipg-camera-toggle');
const ipgRadarToggle = document.getElementById('ipg-radar-toggle');
const cameraFeed = document.getElementById('camera-feed');
const webrtcVideo = document.getElementById('camera-webrtc');
const cameraPlaceholder = document.getElementById('camera-placeholder');
const cameraSource = document.getElementById('camera-source');

// Radar elements
const radarCard = document.getElementById('radar-card');
const radarDisplay = document.getElementById('radar-display');

// Control values
let controlValues = { steering:0, brake:0, accelerator:0, speed_cap:false };
let ipgConnected = false;
let ipgSimulationRunning = false;
let cameraActive = false;
let detectionEnabled = false;
let laneDetectionEnabled = false;
let ipgCameraEnabled = false;
let ipgRadarEnabled = false;

// Driver / safety / heartbeat state
let isDriver = false;
let estopLatched = false;
let heartbeatIntervalId = null;
let heartbeatRate = 200; // ms; overridden by /api/config/client

// WebRTC state
let webrtcEnabled = true;   // overridden by /api/config/client
let pc = null;              // active RTCPeerConnection
let webrtcFallbackTimer = null;

// Show one camera transport ('webrtc' | 'img' | 'none') and hide the others.
function showCameraTransport(which) {
    const placeholderOn = which === 'none';
    cameraPlaceholder.classList.toggle('d-none', !placeholderOn);
    webrtcVideo.classList.toggle('d-none', which !== 'webrtc');
    cameraFeed.classList.toggle('d-none', which !== 'img');
}

function waitForIceComplete(peer) {
    return new Promise(resolve => {
        if (peer.iceGatheringState === 'complete') return resolve();
        const check = () => {
            if (peer.iceGatheringState === 'complete') {
                peer.removeEventListener('icegatheringstatechange', check);
                resolve();
            }
        };
        peer.addEventListener('icegatheringstatechange', check);
        setTimeout(resolve, 2000); // cap the wait for a stubborn browser
    });
}

async function startWebRTC() {
    if (!webrtcEnabled) return;
    stopWebRTC();
    try {
        pc = new RTCPeerConnection();
        pc.addTransceiver('video', { direction: 'recvonly' });
        pc.ontrack = (e) => {
            webrtcVideo.srcObject = e.streams[0];
            showCameraTransport('webrtc');
            if (webrtcFallbackTimer) { clearTimeout(webrtcFallbackTimer); webrtcFallbackTimer = null; }
            cameraSource.textContent = (cameraSource.textContent || 'Camera') + ' · WebRTC';
        };
        await pc.setLocalDescription(await pc.createOffer());
        await waitForIceComplete(pc);
        socket.emit('webrtc_offer', { sdp: pc.localDescription.sdp, type: pc.localDescription.type });
        // If no track arrives within 5s, drop to the base64 transport.
        webrtcFallbackTimer = setTimeout(fallbackToBase64, 5000);
    } catch (err) {
        appendLog('WebRTC start failed: ' + err);
        fallbackToBase64();
    }
}

function stopWebRTC() {
    if (webrtcFallbackTimer) { clearTimeout(webrtcFallbackTimer); webrtcFallbackTimer = null; }
    if (pc) {
        try { pc.close(); } catch (e) {}
        pc = null;
        socket.emit('webrtc_close');
    }
    webrtcVideo.srcObject = null;
}

function fallbackToBase64() {
    if (webrtcFallbackTimer) { clearTimeout(webrtcFallbackTimer); webrtcFallbackTimer = null; }
    if (pc) { try { pc.close(); } catch (e) {} pc = null; }
    socket.emit('camera_transport', { mode: 'fallback' });
    appendLog('Camera: using base64 fallback transport');
}

// Key state tracking
const keyState = { pressTime:{}, lastUpdate:0 };

// Debounce helper
function debounce(func, wait) { 
    let timeout; 
    return function(...args) { 
        clearTimeout(timeout); 
        timeout = setTimeout(() => func.apply(this, args), wait); 
    }; 
}

// Function to add command to the log
function logCommand(cmd, source) {
    const timestamp = new Date().toLocaleTimeString();
    const cmdStr = JSON.stringify(cmd);
    const entry = document.createElement('div');
    entry.innerHTML = `<span class="text-secondary">${timestamp}</span> <span class="text-primary">[${source}]</span> ${cmdStr}`;
    commandLog.insertBefore(entry, commandLog.firstChild);
    
    // Limit entries
    if (commandLog.children.length > 20) {
        commandLog.removeChild(commandLog.lastChild);
    }
}

// Log commands when sent
function updateServerWithLogging() {
    socket.emit('control_change', controlValues);
    logCommand(controlValues, 'Sent');
}

// Replace updateServer with the new function
const updateServer = debounce(updateServerWithLogging, 25);

// Append to feedback log
function appendLog(msg) { 
    const el = document.createElement('div'); 
    el.textContent = `[${new Date().toLocaleTimeString()}] ${msg}`; 
    feedbackLog.appendChild(el); 
    feedbackLog.scrollTop = feedbackLog.scrollHeight; 
}

// Update UI helper
function updateUI() { 
    steeringValue.textContent = `${controlValues.steering}°`; 
    brakeValue.textContent = `${controlValues.brake}%`; 
    acceleratorValue.textContent = `${controlValues.accelerator}%`; 
    
    if (steeringFeedback) steeringFeedback.textContent = `${controlValues.steering}°`; 
    if (brakeFeedback) brakeFeedback.textContent = `${controlValues.brake}%`; 
    if (acceleratorFeedback) acceleratorFeedback.textContent = `${controlValues.accelerator}%`; 
    if (speedCapFeedback) speedCapFeedback.textContent = controlValues.speed_cap ? 'Enabled (60% max)' : 'Disabled'; 
}

// Setup rubberbanding
function setupRubberbanding() {
    // Clear any old event listeners
    steeringSlider.removeEventListener('mouseup', rubberBandSteering);
    steeringSlider.removeEventListener('touchend', rubberBandSteering);
    brakeSlider.removeEventListener('mouseup', rubberBandBrake);
    brakeSlider.removeEventListener('touchend', rubberBandBrake);
    acceleratorSlider.removeEventListener('mouseup', rubberBandAccelerator);
    acceleratorSlider.removeEventListener('touchend', rubberBandAccelerator);
    
    // Add new event listeners
    steeringSlider.addEventListener('mouseup', rubberBandSteering);
    steeringSlider.addEventListener('touchend', rubberBandSteering);
    brakeSlider.addEventListener('mouseup', rubberBandBrake);
    brakeSlider.addEventListener('touchend', rubberBandBrake);
    acceleratorSlider.addEventListener('mouseup', rubberBandAccelerator);
    acceleratorSlider.addEventListener('touchend', rubberBandAccelerator);
    
    // Add event listeners for checkboxes to update rubberbanding
    steeringRubberband.addEventListener('change', () => { 
        console.log("Steering rubberband " + (steeringRubberband.checked ? "enabled" : "disabled"));
    });
    brakeRubberband.addEventListener('change', () => {
        console.log("Brake rubberband " + (brakeRubberband.checked ? "enabled" : "disabled"));
    });
    acceleratorRubberband.addEventListener('change', () => {
        console.log("Accelerator rubberband " + (acceleratorRubberband.checked ? "enabled" : "disabled"));
    });
}

// Separate rubberbanding functions for each control
function rubberBandSteering() {
    if (steeringRubberband && steeringRubberband.checked) {
        console.log("Applying steering rubberband");
        steeringSlider.value = 0;
        controlValues.steering = 0;
        updateUI();
        updateServer();
    }
}

function rubberBandBrake() {
    if (brakeRubberband && brakeRubberband.checked) {
        console.log("Applying brake rubberband");
        brakeSlider.value = 0;
        controlValues.brake = 0;
        updateUI();
        updateServer();
    }
}

function rubberBandAccelerator() {
    if (acceleratorRubberband && acceleratorRubberband.checked) {
        console.log("Applying accelerator rubberband");
        acceleratorSlider.value = 0;
        controlValues.accelerator = 0;
        updateUI();
        updateServer();
    }
}

// Heartbeat: while we hold control, send a deadman heartbeat at the
// server-mandated cadence. This is NOT user-disableable — if it stops (tab
// frozen, network dropped), the server watchdog fails the vehicle safe.
function startHeartbeat() {
    if (heartbeatIntervalId) return;
    heartbeatIntervalId = setInterval(() => {
        if (isDriver) socket.emit('control_heartbeat');
    }, heartbeatRate);
}

function stopHeartbeat() {
    if (heartbeatIntervalId) {
        clearInterval(heartbeatIntervalId);
        heartbeatIntervalId = null;
    }
}

// Enable/disable all local control inputs (spectator vs driver, e-stop lock).
function setInputsEnabled(enabled) {
    [steeringSlider, brakeSlider, acceleratorSlider, speedCap,
     steeringRubberband, brakeRubberband, acceleratorRubberband].forEach(el => {
        if (el) el.disabled = !enabled;
    });
}

// Reflect driver + e-stop state in the UI and gate input.
function applyControlGating() {
    const canDrive = isDriver && !estopLatched;
    setInputsEnabled(canDrive);
    driverBadge.textContent = isDriver ? 'DRIVER' : 'VIEW ONLY';
    driverBadge.className = 'badge ' + (isDriver ? 'bg-success' : 'bg-secondary');
    takeControlBtn.textContent = isDriver ? 'Release Control' : 'Take Control';
}

// Function to refresh Arduino status
function refreshArduinoStatus() {
    fetch('/api/arduino/status')
        .then(r => r.json())
        .then(data => {
            if (data.count === 0) {
                arduinoConnections.innerHTML = '<div class="alert alert-warning">No Arduino boards connected</div>';
                return;
            }
            
            let html = '<div class="list-group">';
            
            Object.entries(data.connections).forEach(([port, info]) => {
                const statusClass = info.connected ? 'bg-success' : 'bg-danger';
                const roleBadge = info.role ? 
                    `<span class="badge bg-info ms-2">${info.role}</span>` : 
                    '<span class="badge bg-secondary ms-2">No role</span>';
                
                html += `
                <div class="list-group-item">
                    <div class="d-flex justify-content-between align-items-center">
                        <div>
                            <span class="badge ${statusClass} me-2">${info.connected ? 'Connected' : 'Disconnected'}</span>
                            <strong>${port}</strong>
                            ${roleBadge}
                        </div>
                        <div class="btn-group" role="group">
                            <button class="btn btn-sm btn-outline-primary assign-role" data-port="${port}">
                                Assign Role
                            </button>
                            <button class="btn btn-sm btn-outline-danger disconnect-arduino" data-port="${port}">
                                Disconnect
                            </button>
                        </div>
                    </div>
                    <div class="mt-2 small text-muted">
                        Last data: ${info.last_data || 'No data'}
                    </div>
                </div>`;
            });
            
            html += '</div>';
            arduinoConnections.innerHTML = html;
            
            // Add event listeners to the new buttons
            document.querySelectorAll('.assign-role').forEach(btn => {
                btn.addEventListener('click', () => {
                    const port = btn.getAttribute('data-port');
                    showRoleAssignmentModal(port);
                });
            });
            
            document.querySelectorAll('.disconnect-arduino').forEach(btn => {
                btn.addEventListener('click', () => {
                    const port = btn.getAttribute('data-port');
                    disconnectArduino(port);
                });
            });
        })
        .catch(e => {
            arduinoConnections.innerHTML = `<div class="alert alert-danger">Error: ${e}</div>`;
        });
}

// Function to show a modal for role assignment
function showRoleAssignmentModal(port) {
    // Create a Bootstrap modal
    const modalHtml = `
    <div class="modal fade" id="roleModal" tabindex="-1" aria-hidden="true">
        <div class="modal-dialog">
            <div class="modal-content">
                <div class="modal-header">
                    <h5 class="modal-title">Assign Role to ${port}</h5>
                    <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
                </div>
                <div class="modal-body">
                    <div class="mb-3">
                        <label for="role-select" class="form-label">Select Role</label>
                        <select class="form-select" id="role-select">
                            <option value="main">Main Controller</option>
                            <option value="steering">Steering Controller</option>
                            <option value="motor">Motor Controller</option>
                            <option value="sensors">Sensor Controller</option>
                            <option value="custom">Custom</option>
                        </select>
                    </div>
                    <div class="mb-3 d-none" id="custom-role-div">
                        <label for="custom-role" class="form-label">Custom Role Name</label>
                        <input type="text" class="form-control" id="custom-role">
                    </div>
                </div>
                <div class="modal-footer">
                    <button type="button" class="btn btn-secondary" data-bs-dismiss="modal">Cancel</button>
                    <button type="button" class="btn btn-primary" id="save-role">Save</button>
                </div>
            </div>
        </div>
    </div>`;
    
    // Add the modal to the DOM
    document.body.insertAdjacentHTML('beforeend', modalHtml);
    
    // Get references to the modal elements
    const modal = document.getElementById('roleModal');
    const roleSelect = document.getElementById('role-select');
    const customRoleDiv = document.getElementById('custom-role-div');
    const customRoleInput = document.getElementById('custom-role');
    const saveRoleBtn = document.getElementById('save-role');
    
    // Show/hide custom role input based on selection
    roleSelect.addEventListener('change', () => {
        if (roleSelect.value === 'custom') {
            customRoleDiv.classList.remove('d-none');
        } else {
            customRoleDiv.classList.add('d-none');
        }
    });
    
    // Handle save button click
    saveRoleBtn.addEventListener('click', () => {
        let role = roleSelect.value;
        if (role === 'custom') {
            role = customRoleInput.value.trim();
            if (!role) {
                alert('Please enter a custom role name');
                return;
            }
        }
        
        // Send the role assignment to the server
        fetch('/api/arduino/assign_role', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({port, role})
        })
        .then(r => r.json())
        .then(data => {
            if (data.success) {
                appendLog(`Assigned role '${role}' to Arduino on ${port}`);
                // Close the modal
                const bsModal = bootstrap.Modal.getInstance(modal);
                bsModal.hide();
                // Refresh Arduino status
                refreshArduinoStatus();
            } else {
                alert(`Error: ${data.error}`);
            }
        })
        .catch(e => {
            alert(`Error: ${e}`);
        });
    });
    
    // Show the modal
    const bsModal = new bootstrap.Modal(modal);
    bsModal.show();
    
    // Clean up the modal when it's hidden
    modal.addEventListener('hidden.bs.modal', () => {
        modal.remove();
    });
}

// Function to disconnect a specific Arduino
function disconnectArduino(port) {
    if (confirm(`Are you sure you want to disconnect from ${port}?`)) {
        fetch(`/api/arduino/disconnect?port=${encodeURIComponent(port)}`, {
            method: 'POST'
        })
        .then(r => r.json())
        .then(data => {
            if (data.success) {
                appendLog(`Disconnected from Arduino on ${port}`);
                refreshArduinoStatus();
            } else {
                alert(`Error: ${data.error}`);
            }
        })
        .catch(e => {
            alert(`Error: ${e}`);
        });
    }
}

// Slider inputs
steeringSlider.oninput = () => { 
    controlValues.steering = parseInt(steeringSlider.value); 
    updateUI(); 
    updateServer(); 
};

brakeSlider.oninput = () => { 
    controlValues.brake = parseInt(brakeSlider.value); 
    updateUI(); 
    updateServer(); 
};

acceleratorSlider.oninput = () => { 
    controlValues.accelerator = parseInt(acceleratorSlider.value); 
    updateUI(); 
    updateServer(); 
};

// Speed cap
speedCap.onchange = () => { 
    controlValues.speed_cap = speedCap.checked; 
    if (controlValues.speed_cap && controlValues.accelerator > 60) { 
        controlValues.accelerator = 60; 
        acceleratorSlider.value = 60; 
    } 
    updateUI(); 
    updateServer(); 
};

// Polling controls
// Take / release driver control
takeControlBtn.onclick = () => {
    socket.emit(isDriver ? 'release_control' : 'take_control');
};

// Reset a latched emergency stop
estopReset.onclick = () => {
    socket.emit('estop_reset');
};

// Arduino management controls
scanArduinos.addEventListener('click', () => {
    appendLog("Scanning for Arduino boards...");
    fetch('/api/arduino/scan', {method: 'POST'})
        .then(r => r.json())
        .then(data => {
            appendLog(`Found ${data.count} Arduino board(s)`);
            refreshArduinoStatus();
        })
        .catch(e => {
            alert(`Error: ${e}`);
        });
});

disconnectAllArduinos.addEventListener('click', () => {
    if (confirm('Are you sure you want to disconnect from all Arduino boards?')) {
        fetch('/api/arduino/disconnect_all', {method: 'POST'})
            .then(r => r.json())
            .then(data => {
                appendLog("Disconnected from all Arduino boards");
                refreshArduinoStatus();
            })
            .catch(e => {
                alert(`Error: ${e}`);
            });
    }
});

// Emergency stop — latched on the server. Zero locally for instant UX, but the
// authoritative action is the server-side latch via the emergency_stop event.
emergencyStop.onclick = () => {
    controlValues = { steering: 0, brake: 100, accelerator: 0, speed_cap: false };
    steeringSlider.value = 0;
    brakeSlider.value = 100;
    acceleratorSlider.value = 0;
    speedCap.checked = false;
    updateUI();
    socket.emit('emergency_stop');
};

// Socket events
socket.on('control_update', data => { 
    controlValues = data; 
    [ 
        ['steering', steeringSlider],
        ['brake', brakeSlider],
        ['accelerator', acceleratorSlider] 
    ].forEach(([k, el]) => { 
        if (parseInt(el.value) !== data[k]) el.value = data[k]; 
    }); 
    speedCap.checked = data.speed_cap; 
    updateUI(); 
});

socket.on('arduino_response', d => { 
    let sourceText = d.port ? `Arduino (${d.port})` : 'Arduino';
    if (d.role) {
        sourceText += ` [${d.role}]`;
    }
    
    const message = `${sourceText}: ${d.data}`;
    appendLog(message);
});

socket.on('connect', () => { 
    connectionStatusIcon.className = 'status-indicator status-connected'; 
    connectionText.textContent = 'Connected'; 
    appendLog('WebSocket connected'); 
});

socket.on('disconnect', () => {
    connectionStatusIcon.className = 'status-indicator status-disconnected';
    connectionText.textContent = 'Disconnected';
    appendLog('WebSocket disconnected');
    isDriver = false;
    stopHeartbeat();
    applyControlGating();
});

// --- Safety / driver arbitration ---
socket.on('driver_status_self', data => {
    isDriver = !!data.you_are_driver;
    if (isDriver) startHeartbeat(); else stopHeartbeat();
    applyControlGating();
    appendLog(isDriver ? 'You are the DRIVER' : 'You are VIEW ONLY');
});

socket.on('driver_status', data => {
    // If someone else holds control and it isn't us, reflect spectator state.
    if (!data.driver_present && isDriver) {
        isDriver = false;
        stopHeartbeat();
        applyControlGating();
    }
});

socket.on('control_denied', data => {
    appendLog(`Control denied: ${data.reason}` +
              (data.fields ? ` (${data.fields.join(', ')})` : ''));
});

socket.on('estop_status', data => {
    estopLatched = !!data.latched;
    if (estopLatched) {
        safetyBanner.textContent = 'EMERGENCY STOP LATCHED' +
            (data.source ? ` — ${data.source}` : '') + ' — press Reset to clear';
        safetyBanner.classList.remove('d-none');
        estopReset.classList.remove('d-none');
    } else {
        safetyBanner.classList.add('d-none');
        estopReset.classList.add('d-none');
    }
    applyControlGating();
});

socket.on('watchdog_triggered', data => {
    appendLog(`WATCHDOG: ${data.reason} — fail-safe applied`);
    safetyBanner.textContent = `WATCHDOG FAIL-SAFE (${data.reason})`;
    safetyBanner.classList.remove('d-none', 'alert-danger');
    safetyBanner.classList.add('alert-warning');
    setTimeout(() => {
        if (!estopLatched) {
            safetyBanner.classList.add('d-none');
            safetyBanner.classList.remove('alert-warning');
            safetyBanner.classList.add('alert-danger');
        }
    }, 2500);
});

// Listen for log messages from server
socket.on('log_message', data => {
    if (data.message) {
        appendLog(data.message);
    }
});

// Listen for command updates from other clients
socket.on('command_update', (data) => {
    logCommand(data, 'Received');
});

// Listen for camera status updates
socket.on('camera_status', (data) => {
    cameraActive = data.active;
    detectionEnabled = data.detection_enabled;
    laneDetectionEnabled = data.lane_detection_enabled;
    ipgCameraEnabled = data.ipg_camera_enabled;
    ipgRadarEnabled = data.ipg_radar_enabled;
    
    cameraToggle.textContent = cameraActive ? 'Stop Camera' : 'Start Camera';
    detectionToggle.disabled = !cameraActive;
    laneToggle.disabled = !cameraActive;
    ipgCameraToggle.disabled = !cameraActive || !ipgConnected;
    ipgRadarToggle.disabled = !cameraActive || !ipgConnected;
    
    detectionToggle.textContent = detectionEnabled ? 'Disable Detection' : 'Enable Detection';
    laneToggle.textContent = laneDetectionEnabled ? 'Disable Lane Detection' : 'Enable Lane Detection';
    ipgCameraToggle.textContent = ipgCameraEnabled ? 'Use Local Camera' : 'Use IPG Camera';
    ipgRadarToggle.textContent = ipgRadarEnabled ? 'Disable Radar' : 'Enable Radar';
    
    if (!cameraActive) {
        stopWebRTC();
        showCameraTransport('none');
        cameraSource.textContent = 'No camera active';
    }
    
    // Show/hide radar card
    if (ipgRadarEnabled) {
        radarCard.classList.remove('d-none');
    } else {
        radarCard.classList.add('d-none');
    }
    
    appendLog(`Camera ${cameraActive ? 'started' : 'stopped'}`);
});

// Listen for camera frames (base64 fallback transport)
socket.on('camera_frame', data => {
    cameraFeed.src = 'data:image/jpeg;base64,' + data.image;
    // Only surface the <img> if WebRTC isn't currently showing video.
    if (webrtcVideo.classList.contains('d-none')) {
        showCameraTransport('img');
    }
    cameraSource.textContent = (data.source || 'Camera active') + ' · fallback';
});

// Listen for radar data
socket.on('radar_data', data => {
    if (data.objects && data.objects.length > 0) {
        // Format radar data for display
        let html = '<div class="p-2 text-white">';
        html += `<p class="mb-1">Detected ${data.objects.length} object(s):</p>`;
        html += '<ul class="mb-0">';
        
        data.objects.forEach(obj => {
            html += `<li>Object ${obj.id}: ${obj.distance.toFixed(1)}m at ${(obj.angle * 180 / Math.PI).toFixed(1)}°, ${obj.relative_speed.toFixed(1)}m/s</li>`;
        });
        
        html += '</ul></div>';
        radarDisplay.innerHTML = html;
    } else {
        radarDisplay.innerHTML = '<div class="text-center text-white pt-5">No radar objects detected</div>';
    }
});

// Listen for IPG status updates
socket.on('ipg_status', data => {
    updateIpgUI(data.connected, data.simulation_running);
});

// Listen for IPG vehicle state updates
socket.on('ipg_vehicle_state', data => {
    // Use vehicle state data if needed
    console.log("Vehicle state update:", data);
});

// IPG status load on page load
fetch('/api/ipg/status').then(r => r.json()).then(d => { 
    ipgConnected = d.connected;
    ipgSimulationRunning = d.simulation_running;
    updateIpgUI(d.connected, d.simulation_running);
    
    // Enable/disable IPG camera toggle based on connection status
    ipgCameraToggle.disabled = !cameraActive || !ipgConnected;
    ipgRadarToggle.disabled = !cameraActive || !ipgConnected;
    
    appendLog(`IPG status: ${d.connected ? 'Connected' : 'Disconnected'}`);
    
    // Set camera and radar enabled states
    if (d.camera_enabled !== undefined) {
        ipgCameraEnabled = d.camera_enabled;
        ipgCameraToggle.textContent = ipgCameraEnabled ? 'Use Local Camera' : 'Use IPG Camera';
    }
    
    if (d.radar_enabled !== undefined) {
        ipgRadarEnabled = d.radar_enabled;
        ipgRadarToggle.textContent = ipgRadarEnabled ? 'Disable Radar' : 'Enable Radar';
        if (ipgRadarEnabled) {
            radarCard.classList.remove('d-none');
        } else {
            radarCard.classList.add('d-none');
        }
    }
}).catch(e => appendLog(`IPG status error: ${e}`));

// Load testruns if IPG is connected
function loadTestruns() {
    if (!ipgConnected) return;
    
    fetch('/api/ipg/get_testruns')
        .then(r => r.json())
        .then(d => {
            if (d.success) {
                // Clear current options
                testrunSelect.innerHTML = '<option value="">Select a TestRun</option>';
                
                // Add testrun options
                d.testruns.forEach(testrun => {
                    const option = document.createElement('option');
                    option.value = testrun;
                    option.textContent = testrun;
                    testrunSelect.appendChild(option);
                });
                
                appendLog(`Loaded ${d.testruns.length} testruns`);
            } else {
                appendLog(`Error loading testruns: ${d.error}`);
            }
        })
        .catch(e => appendLog(`Error loading testruns: ${e}`));
}

// IPG connect/disconnect
ipgConnect.onclick = () => 
    fetch('/api/ipg/connect', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ip: ipgIp.value, port: parseInt(ipgPort.value)})
    })
    .then(r => r.json())
    .then(d => { 
        updateIpgUI(d.connected, false);
        appendLog(d.connected ? 'IPG connected' : 'IPG connect failed');
        
        if (d.connected) {
            loadTestruns();
        }
    })
    .catch(e => appendLog(`IPG connect error: ${e}`));

ipgDisconnect.onclick = () => 
    fetch('/api/ipg/disconnect', {method: 'POST'})
    .then(r => r.json())
    .then(_ => { 
        updateIpgUI(false, false);
        appendLog('IPG disconnected');
    })
    .catch(e => appendLog(`IPG disconnect error: ${e}`));

// Refresh testruns
refreshTestruns.onclick = loadTestruns;

// Start simulation
startSimulation.onclick = () => {
    const testrun = testrunSelect.value;
    
    fetch('/api/ipg/start_simulation', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({testrun: testrun})
    })
    .then(r => r.json())
    .then(d => {
        if (d.success) {
            updateIpgUI(true, true);
            appendLog(`Simulation started${testrun ? ' with testrun: ' + testrun : ''}`);
        } else {
            appendLog(`Error starting simulation: ${d.error}`);
        }
    })
    .catch(e => appendLog(`Error starting simulation: ${e}`));
};

// Stop simulation
stopSimulation.onclick = () => {
    fetch('/api/ipg/stop_simulation', {method: 'POST'})
    .then(r => r.json())
    .then(d => {
        if (d.success) {
            updateIpgUI(true, false);
            appendLog('Simulation stopped');
        } else {
            appendLog(`Error stopping simulation: ${d.error}`);
        }
    })
    .catch(e => appendLog(`Error stopping simulation: ${e}`));
};

function updateIpgUI(conn, running) {
    ipgConnected = conn;
    ipgSimulationRunning = running;
    
    // Update connection status
    ipgStatus.textContent = conn ? 'Connected' : 'Disconnected';
    ipgStatus.className = conn ? 'text-success' : 'text-danger';
    ipgConnect.disabled = conn;
    ipgDisconnect.disabled = !conn;
    
    // Update simulation status
    ipgSimulationStatus.innerHTML = running ? 
        '<span class="badge bg-success">Simulation Running</span>' :
        '<span class="badge bg-secondary">Simulation Stopped</span>';
    
    // Update buttons
    testrunSelect.disabled = !conn;
    refreshTestruns.disabled = !conn;
    startSimulation.disabled = !conn || running;
    stopSimulation.disabled = !conn || !running;
    
    // Update camera/radar toggles
    ipgCameraToggle.disabled = !cameraActive || !conn;
    ipgRadarToggle.disabled = !cameraActive || !conn;
}

// Autonomous mode
autonomousMode.onchange = () => {
    const mode = autonomousMode.checked ? 'AUTONOMOUS' : 'MANUAL';
    socket.emit('control_change', {control_mode: mode});
    appendLog(`Control mode: ${mode}`);
    logCommand({control_mode: mode}, 'Sent');
};

// Camera control
cameraToggle.onclick = () => {
    const starting = !cameraActive;
    socket.emit('camera_control', {action: starting ? 'start' : 'stop'});
    if (starting) { startWebRTC(); } else { stopWebRTC(); showCameraTransport('none'); }
};

// WebRTC signaling responses
socket.on('webrtc_answer', async (d) => {
    if (!pc) return;
    try {
        await pc.setRemoteDescription(d);
    } catch (e) {
        appendLog('WebRTC answer error: ' + e);
        fallbackToBase64();
    }
});
socket.on('webrtc_failed', (d) => {
    appendLog('WebRTC failed server-side: ' + (d && d.reason));
    fallbackToBase64();
});
detectionToggle.onclick = () => socket.emit('camera_control', {action: 'toggle_detection'});
laneToggle.onclick = () => socket.emit('camera_control', {action: 'toggle_lane_detection'});
ipgCameraToggle.onclick = () => socket.emit('camera_control', {action: 'toggle_ipg_camera'});
ipgRadarToggle.onclick = () => socket.emit('camera_control', {action: 'toggle_ipg_radar'});

// Keyboard handling
const KEY_CHECK_INTERVAL = 50;

document.addEventListener('keydown', e => {
    if (['w','s','a','d',' ','g','c','l','p'].includes(e.key.toLowerCase())) e.preventDefault();
    
    const k = e.key.toLowerCase();
    if (!keyState[k]) {
        keyState[k] = true;
        keyState.pressTime[k] = Date.now();
    }
    
    switch(k) {
        case 'g':
            emergencyStop.click();
            break;
        case 'c':
            cameraToggle.click();
            break;
        case 'l':
            if (!laneToggle.disabled) laneToggle.click();
            break;
        case 'p':
            // Take / release driver control with 'p' key
            takeControlBtn.click();
            break;
        case 'r':
            // Refresh Arduino status with 'r' key
            refreshArduinoStatus();
            break;
    }
    
    if (k === 'd' && e.ctrlKey && !detectionToggle.disabled) detectionToggle.click();
});

document.addEventListener('keyup', e => {
    const k = e.key.toLowerCase();
    keyState[k] = false;
    delete keyState.pressTime[k];
    
    if (['w','s'].includes(k) && acceleratorRubberband.checked) {
        controlValues.accelerator = 0;
        acceleratorSlider.value = 0;
        updateUI();
        updateServer();
    }
    
    if (['a','d'].includes(k) && steeringRubberband.checked) {
        controlValues.steering = 0;
        steeringSlider.value = 0;
        updateUI();
        updateServer();
    }
    
    if (k === ' ' && brakeRubberband.checked) {
        controlValues.brake = 0;
        brakeSlider.value = 0;
        updateUI();
        updateServer();
    }
});

setInterval(() => {
    const now = Date.now();
    let updated = false;
    
    Object.keys(keyState.pressTime).forEach(k => {
        if (!keyState[k]) return;
        
        const duration = now - keyState.pressTime[k];
        let inc = 1;
        
        if (duration > 2000) inc = 10;
        else if (duration > 1000) inc = 5;
        else if (duration > 500) inc = 2;
        
        switch(k) {
            case 'w':
                controlValues.accelerator = Math.min(100, controlValues.accelerator + inc);
                acceleratorSlider.value = controlValues.accelerator;
                updated = true;
                break;
            case 's':
                controlValues.accelerator = Math.max(0, controlValues.accelerator - inc);
                acceleratorSlider.value = controlValues.accelerator;
                updated = true;
                break;
            case 'a':
                controlValues.steering = Math.max(-35, controlValues.steering - inc);
                steeringSlider.value = controlValues.steering;
                updated = true;
                break;
            case 'd':
                controlValues.steering = Math.min(35, controlValues.steering + inc);
                steeringSlider.value = controlValues.steering;
                updated = true;
                break;
            case ' ':
                controlValues.brake = Math.min(100, controlValues.brake + 5);
                brakeSlider.value = controlValues.brake;
                updated = true;
                break;
        }
    });
    
    if (controlValues.speed_cap && controlValues.accelerator > 60) {
        controlValues.accelerator = 60;
        acceleratorSlider.value = 60;
        updated = true;
    }
    
    if (updated) {
        updateUI();
        updateServer();
    }
}, KEY_CHECK_INTERVAL);

// Initialize command monitor with current state on load
window.addEventListener('load', () => {
    // Setup rubberbanding
    setupRubberbanding();

    // Pull server-side safety policy (heartbeat cadence) and apply gating.
    fetch('/api/config/client').then(r => r.json()).then(cfg => {
        if (cfg.heartbeat_interval_ms) heartbeatRate = cfg.heartbeat_interval_ms;
        if (typeof cfg.webrtc === 'boolean') webrtcEnabled = cfg.webrtc;
    }).catch(() => {});
    applyControlGating();

    // Log initial control values
    logCommand(controlValues, 'Initial');
    
    // Request current system state
    socket.emit('get_system_state');
    
    // Get Arduino status
    refreshArduinoStatus();
    
    // Refresh status periodically
    setInterval(refreshArduinoStatus, 10000);
});