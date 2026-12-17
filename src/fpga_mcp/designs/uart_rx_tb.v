`timescale 1ns / 1ps

module uart_rx_tb;
    localparam CLKS_PER_BIT = 8;
    localparam BIT_TIME     = CLKS_PER_BIT * 10;

    reg        clk = 1'b0;
    reg        rst = 1'b1;
    reg        rx  = 1'b1;
    wire [7:0] data;
    wire       valid;
    wire       frame_error;
    integer    errors = 0;
    integer    valid_count = 0;
    reg  [7:0] last_data = 8'h00;

    uart_rx #(.CLKS_PER_BIT(CLKS_PER_BIT)) dut (
        .clk(clk), .rst(rst), .rx(rx), .data(data), .valid(valid), .frame_error(frame_error)
    );

    always #5 clk = ~clk;

    always @(posedge clk) begin
        if (valid) begin
            valid_count <= valid_count + 1;
            last_data   <= data;
        end
    end

    task send_byte(input [7:0] value, input stop_bit);
        integer k;
        begin
            rx = 1'b0;
            #(BIT_TIME);
            for (k = 0; k < 8; k = k + 1) begin
                rx = value[k];
                #(BIT_TIME);
            end
            rx = stop_bit;
            #(BIT_TIME);
            rx = 1'b1;
            #(BIT_TIME);
        end
    endtask

    task expect_byte(input [7:0] value, input integer count);
        begin
            if (valid_count !== count) begin
                $display("FAIL: expected %0d valid pulses, saw %0d (byte 0x%02h)", count, valid_count, value);
                errors = errors + 1;
            end else if (last_data !== value) begin
                $display("FAIL: sent 0x%02h, received 0x%02h", value, last_data);
                errors = errors + 1;
            end
        end
    endtask

    initial begin
        $dumpfile("uart_rx_tb.vcd");
        $dumpvars(0, uart_rx_tb);
        repeat (3) @(posedge clk);
        rst = 1'b0;
        repeat (2) @(posedge clk);

        send_byte(8'h5A, 1'b1);
        expect_byte(8'h5A, 1);
        send_byte(8'hC3, 1'b1);
        expect_byte(8'hC3, 2);
        send_byte(8'h00, 1'b1);
        expect_byte(8'h00, 3);
        send_byte(8'hFF, 1'b1);
        expect_byte(8'hFF, 4);

        // A missing stop bit must raise frame_error and must not pulse valid.
        send_byte(8'h3C, 1'b0);
        if (valid_count !== 4) begin
            $display("FAIL: valid pulsed on a framing error");
            errors = errors + 1;
        end
        if (frame_error !== 1'b1) begin
            $display("FAIL: frame_error not raised for a missing stop bit");
            errors = errors + 1;
        end

        if (errors == 0) $display("PASS: uart_rx_tb");
        else $display("FAIL: uart_rx_tb with %0d errors", errors);
        $finish;
    end
endmodule
